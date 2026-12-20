"""
申請書の読み取り＆仕分けテスト（完全ローカル）

  1. 四隅の■マーカーで傾き・ゆがみを補正（見つからなければ元画像のまま）
  2. ローカルVLM（Ollama / qwen3-vl）でタイトルを読み、様式を判定
  3. 様式ごとの項目を JSON で読み取り
  4. 形式チェック（電話番号・日付・申請日が今日に近いか など）をして、要確認の欄に印を付ける
     様式データにある欄の位置で切り出し、要確認の欄を読み直す（--mode page で無効）
  5. 申請書名フォルダ（out/<申請書名>/）へ画像と結果JSONを保存、results.csv に追記

使い方:
  python read_forms.py 画像ファイル [--model qwen3-vl:8b] [--out out]
"""

import argparse
import base64
import csv
import io
import json
import os
import re
import shutil
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps

BASE = Path(__file__).resolve().parent
FIELDS_JSON = BASE / "forms" / "fields.json"
# Docker では compose.yaml の OLLAMA_HOST（例: http://host.docker.internal:11434）を使う
OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
OLLAMA_URL = OLLAMA_HOST + "/api/chat"
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}

# 様式の寸法（mm）：A4、四隅マーカーは 8mm 内側・一辺 7mm → 中心は端から 11.5mm
PAGE_W, PAGE_H = 210.0, 297.0
MK_C = 11.5
PX_PER_MM = 6  # 補正後の解像度（約150dpi）


# ------------------------------------------------------------
# 画像の読み込みと補正
# ------------------------------------------------------------
def load_image(path: Path) -> np.ndarray:
    """EXIFの回転を反映して BGR 画像で返す（スマホ写真の横倒し対策）"""
    img = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    return cv2.cvtColor(np.array(img), cv2.COLOR_RGB2BGR)


def find_markers(bgr: np.ndarray):
    """四隅の黒い正方形マーカーの中心を探す。4つそろわなければ None"""
    h, w = bgr.shape[:2]
    scale = 1600 / max(h, w)
    small = cv2.resize(bgr, None, fx=scale, fy=scale) if scale < 1 else bgr.copy()
    if scale >= 1:
        scale = 1.0
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    gray = cv2.GaussianBlur(gray, (5, 5), 0)
    otsu, _ = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    # 背景が暗いと大津の閾値では背景とマーカーがつながるので、より暗い閾値でも試す
    for t in (otsu, 70, 45):
        _, th = cv2.threshold(gray, t, 255, cv2.THRESH_BINARY_INV)
        pts = _pick_markers(th)
        if pts is not None:
            return pts / scale
    return None


def _pick_markers(th: np.ndarray):
    # 机などの暗い背景が用紙を囲むと、外周だけの探索では内側のマーカーが拾えないため全輪郭を見る
    contours, _ = cv2.findContours(th, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)

    sh, sw = th.shape
    min_side = min(sh, sw)
    cands = []
    for c in contours:
        area = cv2.contourArea(c)
        x, y, bw, bh = cv2.boundingRect(c)
        side = max(bw, bh)
        # マーカーは短辺の 1.5〜8% 程度の大きさ、ほぼ正方形、中まで黒く塗りつぶし
        if not (0.015 * min_side < side < 0.08 * min_side):
            continue
        if not (0.7 < bw / max(bh, 1) < 1.4):
            continue
        if area / (bw * bh) < 0.8:
            continue
        cands.append((x + bw / 2, y + bh / 2))
    if len(cands) < 4:
        return None

    corners = [(0, 0), (sw, 0), (sw, sh), (0, sh)]  # 左上・右上・右下・左下
    picked = []
    for cx, cy in corners:
        best = min(cands, key=lambda p: (p[0] - cx) ** 2 + (p[1] - cy) ** 2)
        # 画像の角から遠すぎる候補は採用しない（対角線の30%以内）
        if ((best[0] - cx) ** 2 + (best[1] - cy) ** 2) ** 0.5 > 0.3 * (sw ** 2 + sh ** 2) ** 0.5:
            return None
        picked.append(best)
    if len({p for p in picked}) < 4:
        return None
    q = np.array(picked, dtype=np.float32)
    # 形のチェック：凸の四角形で、縦横比がマーカー配置（274mm / 187mm）に近いこと
    if not cv2.isContourConvex(q.reshape(-1, 1, 2)):
        return None
    width = (np.linalg.norm(q[1] - q[0]) + np.linalg.norm(q[2] - q[3])) / 2
    height = (np.linalg.norm(q[3] - q[0]) + np.linalg.norm(q[2] - q[1])) / 2
    expected = (PAGE_H - 2 * MK_C) / (PAGE_W - 2 * MK_C)
    if not (0.75 * expected < height / max(width, 1) < 1.25 * expected):
        return None
    return q


def deskew(bgr: np.ndarray):
    """マーカーが見つかれば A4 の正面画像に変換。戻り値: (画像, 補正したか)"""
    pts = find_markers(bgr)
    if pts is None:
        return bgr, False
    W, H = int(PAGE_W * PX_PER_MM), int(PAGE_H * PX_PER_MM)
    m = MK_C * PX_PER_MM
    dst = np.array([[m, m], [W - m, m], [W - m, H - m], [m, H - m]], dtype=np.float32)
    M = cv2.getPerspectiveTransform(pts, dst)
    return cv2.warpPerspective(bgr, M, (W, H), borderValue=(255, 255, 255)), True


def to_b64_jpeg(bgr: np.ndarray, max_side: int = 1600) -> str:
    h, w = bgr.shape[:2]
    s = max_side / max(h, w)
    if s < 1:
        bgr = cv2.resize(bgr, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, 92])
    return base64.b64encode(buf.tobytes()).decode()


# ------------------------------------------------------------
# Ollama 呼び出し
# ------------------------------------------------------------
# qwen3-vl は think:false でも画像によっては思考を始め、上限まで考え続けて空の回答になる。
# 「思考は空、回答は { から始まる」ところまでをこちらで書いておき、続きだけを書かせる。
PREFILL = "<think>\n\n</think>\n\n{"


def ask_vlm(model: str, prompt: str, img_b64: str, keys: list) -> dict:
    key_list = "、".join(f'"{k}"' for k in keys)
    content = prompt + f"\n\n回答は {key_list} をキーとするJSONオブジェクト1つだけを出力してください。"
    body = {
        "model": model,
        "messages": [
            {"role": "user", "content": content, "images": [img_b64]},
            {"role": "assistant", "content": PREFILL},
        ],
        "stream": False,
        "think": False,
        # num_predict: 同じ文字を延々と出し続ける暴走を止める上限（項目JSONは数百トークンで足りる）
        "options": {"temperature": 0, "num_ctx": 8192, "num_predict": 600, "repeat_penalty": 1.1},
    }
    req = urllib.request.Request(
        OLLAMA_URL, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=600) as r:
        res = json.loads(r.read())
    text = "{" + res["message"]["content"]
    m = re.search(r"\{.*\}", text, re.S)
    try:
        data = json.loads(m.group(0)) if m else {}
    except json.JSONDecodeError:
        data = {}
    return {k: str(data.get(k, "") or "") for k in keys}


# ------------------------------------------------------------
# 様式の判定
# ------------------------------------------------------------
def classify(model: str, img_b64: str, forms: list):
    prompt = (
        "この書類の左上にある様式番号（例：様式第1号）と、中央上部の大きなタイトルを、"
        "見えたとおりに書き写してください。"
    )
    ans = ask_vlm(model, prompt, img_b64, ["様式番号", "タイトル"])
    seen = (ans.get("様式番号", "") + " " + ans.get("タイトル", "")).replace(" ", "").replace("　", "")
    seen = seen.translate(str.maketrans("０１２３４５６７８９", "0123456789"))

    best, best_score = None, 0
    for f in forms:
        score = 0
        if f["title"] in seen:
            score += 10
        if f["form_no"] in seen:
            score += 5
        # タイトルの一部だけ読めた場合の救済（2文字ずつの一致数）
        bigrams = {f["title"][i:i + 2] for i in range(len(f["title"]) - 1)}
        score += sum(1 for b in bigrams if b in seen) / max(len(bigrams), 1) * 4
        if score > best_score:
            best, best_score = f, score
    return (best if best_score >= 3 else None), ans


# ------------------------------------------------------------
# 項目の読み取りと形式チェック
# ------------------------------------------------------------
TYPE_HINT = {
    "date": "日付。「令和○年○月○日」の形で",
    "date_era": "生年月日。✓が付いた元号も含めて「平成○年○月○日」の形で",
    "kana": "ひらがな",
    "name": "人名",
    "address": "住所（印刷済みの「みほん市」も含めて全文）",
    "phone": "電話番号（数字とハイフン）",
    "number": "数字のみ",
    "time_range": "「○時○分～○時○分」の形で",
    "text": "記入された文字",
}


def extract(model: str, img_b64: str, form: dict) -> dict:
    keys, lines = [], []
    for f in form["fields"]:
        keys.append(f["key"])
        if f["type"] == "choice":
            lines.append(f"- {f['key']}：✓や○が付いている選択肢（{'・'.join(f['options'])}）。なければ「未選択」")
        elif f["type"] == "date_era":
            eras = "・".join(f.get("options") or ["大正", "昭和", "平成", "令和"])
            lines.append(f"- {f['key']}：✓が付いている元号（{eras}）と、手書きの年・月・日。「平成○年○月○日」の形で")
        else:
            lines.append(f"- {f['key']}：{TYPE_HINT.get(f['type'], '記入された文字')}")
    prompt = _extract_prompt(form, lines)
    values = ask_vlm(model, prompt, img_b64, keys)
    if not any(v.strip() for v in values.values()):
        values = ask_vlm(model, prompt, img_b64, keys)  # 空のときは1回だけやり直す
    return values


# ------------------------------------------------------------
# 欄ごとに切り出して読む（補正済み画像のみ）
# ------------------------------------------------------------
def crop_mm(fixed: np.ndarray, box: list, pad: float = 0.0) -> np.ndarray:
    """補正後A4画像から、mm指定の矩形 [x0, y0, x1, y1] を切り出す"""
    h, w = fixed.shape[:2]
    x0, y0, x1, y1 = box
    xa = max(0, int((x0 - pad) * PX_PER_MM))
    ya = max(0, int((y0 - pad) * PX_PER_MM))
    xb = min(w, int((x1 + pad) * PX_PER_MM))
    yb = min(h, int((y1 + pad) * PX_PER_MM))
    return fixed[ya:yb, xa:xb]


def checkbox_score(fixed: np.ndarray, box: list) -> float:
    """チェック枠の内側にある黒画素の割合。✓があると高くなる"""
    crop = crop_mm(fixed, box, pad=0.4)
    if crop.size == 0:
        return 0.0
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    # 枠線を除くため、内側だけを見る
    ih, iw = gray.shape
    m = max(1, int(min(ih, iw) * 0.28))
    inner = gray[m:ih - m, m:iw - m]
    if inner.size == 0:
        return 0.0
    return float((inner < 140).mean())


def read_checks(fixed: np.ndarray, checks: dict) -> str:
    """チェック枠の位置データから、✓が付いた選択肢を返す。決まらなければ空文字"""
    if not checks:
        return ""
    scores = {name: checkbox_score(fixed, box) for name, box in checks.items()}
    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    best_name, best = ranked[0]
    second = ranked[1][1] if len(ranked) > 1 else 0.0
    # 空き枠の内側はほぼ白。✓がある枠だけがはっきり濃くなる
    if best >= 0.08 and best >= second + 0.04:
        return best_name
    return ""


CROP_HINT = {
    "date": "「令和」「年」「月」「日」は印刷済みです。その間に手書きされた数字を読み、「令和○年○月○日」の形で書いてください。"
            "数字の1は斜めの短い線で書かれることがあります。",
    "kana": "ひらがなを1文字ずつ、濁点・半濁点・小さい文字に注意して書き写してください。",
    "name": "手書きの人名を書き写してください。",
    "address": "印刷済みの「みほん市」に続けて手書きされた住所を、「みほん市」から全文書いてください。",
    "phone": "手書きの電話番号を数字とハイフンで書いてください。",
    "number": "手書きの数字だけを書いてください（単位は不要）。",
    "time_range": "「時」「分」「～」は印刷済みです。手書きの数字を読み「○時○分～○時○分」の形で書いてください。",
    "text": "手書きの文字を1文字ずつ書き写してください。カタカナの場合は小さい文字（ァ・ッ・ャ など）や長音「ー」も見落とさないでください。",
}


def read_field(model: str, crop_b64: str, field: dict) -> str:
    key, t = field["key"], field["type"]
    head = f"これは申請書の「{key}」欄を切り出した画像です。記入された内容を答えてください。\n"
    tail = "\n読めない文字は□にし、推測で補完しないでください。記入がなければ空文字にしてください。"
    if t == "date_era":
        prompt = (head + "印刷済みの「年」「月」「日」の間に手書きされた数字を読み、"
                  "「○年○月○日」の形で答えてください。" + tail)
        a = ask_vlm(model, prompt, crop_b64, ["年", "月", "日"])
        if not any(a[k].strip() for k in ("年", "月", "日")):
            return ""
        return f"{a['年'].strip()}年{a['月'].strip()}月{a['日'].strip()}日"
    if t == "choice":
        prompt = (head + f"記入欄には選択肢（{'・'.join(field['options'])}）が印刷され、それぞれ□があります。"
                  "✓や○が付いている選択肢を1つ答えてください。どれにも付いていなければ「未選択」と答えてください。" + tail)
        return ask_vlm(model, prompt, crop_b64, ["選択"])["選択"].strip()
    prompt = head + CROP_HINT.get(t, CROP_HINT["text"]) + tail
    return ask_vlm(model, prompt, crop_b64, ["値"])["値"].strip()


def reread_by_crop(model: str, fixed: np.ndarray, form: dict, keys: list) -> dict:
    """指定した欄だけを、様式データにある位置で切り出して読み直す。戻り値: {key: 読み直した値}"""
    out = {}
    for f in form["fields"]:
        if f["key"] not in keys or "box" not in f:
            continue
        if f["type"] == "choice" and f.get("checks"):
            picked = read_checks(fixed, f["checks"])
            if picked:
                out[f["key"]] = picked
                continue
        if f["type"] == "date_era":
            era = read_checks(fixed, f.get("checks") or {})
            date_box = f.get("date_box") or f["box"]
            date_part = read_field(model, to_b64_jpeg(crop_mm(fixed, date_box)), f)
            if era and date_part:
                out[f["key"]] = f"{era}{date_part}"
            elif date_part:
                out[f["key"]] = date_part
            elif era:
                out[f["key"]] = era
            continue
        out[f["key"]] = read_field(model, to_b64_jpeg(crop_mm(fixed, f["box"])), f)
    return out


def _extract_prompt(form: dict, lines: list) -> str:
    return (
        f"これは「{form['title']}」です。表の各欄に手書きで記入された内容を読み取ってください。\n"
        "左の灰色の欄が項目名、右の白い欄が記入欄です。\n"
        + "\n".join(lines)
        + "\n\n読めない文字は□にしてください。推測で補完しないでください。"
        "記入がない欄は空文字にしてください。"
    )


ERA_MAX = {"大正": 15, "昭和": 64, "平成": 31, "令和": datetime.now().year - 2018 + 1}
ERA_NAMES = ("大正", "昭和", "平成", "令和")


def _era_ok(z: str) -> bool:
    """元号ごとの年の範囲（例：平成は31年まで）と、月日の範囲を確かめる"""
    m = re.search(r"(大正|昭和|平成|令和)?\D*?(\d+)\s*年\s*(\d+)\s*月\s*(\d+)\s*日", z)
    if not m:
        return True
    era, y, mo, d = m.group(1), int(m.group(2)), int(m.group(3)), int(m.group(4))
    if not (1 <= mo <= 12 and 1 <= d <= 31):
        return False
    return era is None or 1 <= y <= ERA_MAX[era]


ERA_BASE = {"大正": 1911, "昭和": 1925, "平成": 1988, "令和": 2018}


def to_date(z: str, default_era: str = "令和"):
    """「令和8年12月13日」→ date。読めなければ None"""
    m = re.search(r"(大正|昭和|平成|令和)?\D*?(\d+)\s*年\s*(\d+)\s*月\s*(\d+)\s*日", z)
    if not m:
        return None
    era = m.group(1) or default_era
    try:
        return datetime(ERA_BASE[era] + int(m.group(2)), int(m.group(3)), int(m.group(4))).date()
    except ValueError:
        return None


def _when_issue(when: str, z: str):
    """申請日は今日の前後1か月以内、使用日は今日から1年以内の未来、を期待する"""
    d = to_date(z)
    if d is None:
        return "存在しない日付"
    diff = (d - datetime.now().date()).days
    if when == "today" and abs(diff) > 31:
        return f"申請日が今日から{abs(diff)}日離れている"
    if when == "future" and not (-1 <= diff <= 400):
        return "使用日が過去または1年以上先"
    return None


def check(form: dict, values: dict) -> dict:
    """欄ごとの要確認理由を返す（空なら問題なし）"""
    issues = {}
    for f in form["fields"]:
        k, t = f["key"], f["type"]
        v = (values.get(k) or "").strip()
        z = v.translate(str.maketrans("０１２３４５６７８９－ー", "0123456789--"))
        if not v or v == "未選択":
            issues[k] = "未記入"
        elif "□" in v:
            issues[k] = "読めない文字あり"
        elif t == "phone" and not re.fullmatch(r"0\d{1,4}-?\d{1,4}-?\d{3,4}", z.replace(" ", "")):
            issues[k] = "電話番号の形式ではない"
        elif t == "phone" and len(re.sub(r"\D", "", z)) not in (10, 11):
            issues[k] = "電話番号の桁数が不正"
        elif t in ("date", "date_era") and not re.search(r"\d+\s*年\s*\d+\s*月\s*\d+\s*日", z):
            issues[k] = "日付の形式ではない"
        elif t == "date_era" and sum(e in v for e in ERA_NAMES) != 1:
            issues[k] = "元号（✓の付いたもの）を特定できない"
        elif t in ("date", "date_era") and not _era_ok(z):
            issues[k] = "ありえない年（元号の範囲外）"
        elif t == "date" and f.get("when") and _when_issue(f["when"], z):
            issues[k] = _when_issue(f["when"], z)
        elif t == "number" and not re.fullmatch(r"\d+", re.sub(r"[個人\s]", "", z)):
            issues[k] = "数字ではない"
        elif t == "kana" and not re.fullmatch(r"[ぁ-んー\s　]+", v):
            issues[k] = "ひらがな以外を含む"
    return issues


# ------------------------------------------------------------
# メイン
# ------------------------------------------------------------
def safe(s: str) -> str:
    return re.sub(r'[\\/:*?"<>|\s□]+', "", s)[:20] or "不明"


def load_forms() -> list:
    return json.loads(FIELDS_JSON.read_text(encoding="utf-8"))["forms"]


def find_form(forms: list, rec: dict):
    label = rec.get("様式", "")
    for form in forms:
        if f"{form['form_no']} {form['title']}" == label:
            return form
    return None


def save_folder_name(form: dict | None) -> str:
    """保存フォルダ名。様式が分かれば申請書名、分からなければ要確認"""
    return form["title"] if form else "要確認"


def reread_one_field(model: str, fixed_path: Path, form: dict, key: str) -> str:
    """補正済み画像から、指定した1欄だけを切り出して読み直す"""
    bgr = load_image(fixed_path)
    return reread_by_crop(model, bgr, form, [key]).get(key, "")


def save_correction(rec: dict, values: dict, forms: list, out: Path) -> dict:
    """画面で直した項目を結果JSONと results.csv に書き戻す"""
    old_values = dict(rec.get("項目") or {})
    form = find_form(forms, rec)
    rec["項目"] = values
    rec["要確認"] = check(form, values) if form else {}
    rec["修正済み"] = True

    json_path = Path(rec.get("結果JSONパス", ""))
    if json_path:
        json_path.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")

    csv_path = out / "results.csv"
    if csv_path.exists():
        with csv_path.open(encoding="utf-8-sig", newline="") as fp:
            rows = list(csv.reader(fp))
        if rows:
            old_json = json.dumps(old_values, ensure_ascii=False)
            new_json = json.dumps(values, ensure_ascii=False)
            issues_json = json.dumps(rec["要確認"], ensure_ascii=False)
            updated = False
            for i in range(len(rows) - 1, 0, -1):
                row = rows[i]
                if len(row) >= 6 and row[1] == rec.get("file") and row[2] == rec.get("様式") and row[4] == old_json:
                    row[4] = new_json
                    row[5] = issues_json
                    updated = True
                    break
            if not updated:
                for i in range(len(rows) - 1, 0, -1):
                    row = rows[i]
                    if len(row) >= 6 and row[1] == rec.get("file") and row[2] == rec.get("様式"):
                        row[4] = new_json
                        row[5] = issues_json
                        break
            with csv_path.open("w", encoding="utf-8-sig", newline="") as fp:
                csv.writer(fp).writerows(rows)
    return rec


def process(path: Path, model: str, out: Path, forms: list, mode: str = "reread", on_step=None) -> dict:
    def step(name: str):
        if on_step:
            on_step(name)

    t0 = time.time()
    step("deskew")
    bgr = load_image(path)
    fixed, deskewed = deskew(bgr)
    img_b64 = to_b64_jpeg(fixed)

    step("classify")
    form, seen = classify(model, img_b64, forms)
    rec = {
        "file": path.name,
        "補正": "四隅マーカーで補正" if deskewed else "補正なし",
        "読み取ったタイトル": seen,
    }
    if form is None:
        rec.update({"様式": "判定できず", "仕分け先": "要確認"})
        dest = out / "要確認"
        values, issues = {}, {}
    else:
        step("extract")
        values = extract(model, img_b64, form)
        issues = check(form, values)
        rereads = {}
        # ページ全体で読んだあと、様式データにある位置で欄を切り出して読み直す
        # （切り出しはマーカー補正できたときだけ。チェック欄は画像処理、ほかは1欄ごとにモデルを呼ぶ）
        if mode == "reread" and deskewed:
            keys = [f["key"] for f in form["fields"]
                    if f["type"] in ("date_era", "choice") or f["key"] in issues]
            for k, v in reread_by_crop(model, fixed, form, keys).items():
                rereads[k] = {"ページ全体": values[k], "切り出し": v}
                if v:
                    values[k] = v
            issues = check(form, values)
        rec.update({"様式": f"{form['form_no']} {form['title']}", "仕分け先": form["title"],
                    "読み直した欄": rereads})
        dest = out / save_folder_name(form)
    step("save")
    rec.update({"項目": values, "要確認": issues, "処理秒": round(time.time() - t0, 1)})

    dest.mkdir(parents=True, exist_ok=True)
    name_val = next((values[k] for k in values if "氏名" in k), "")
    stem = f"{datetime.now():%Y%m%d_%H%M%S}_{form['id'] if form else 'UNK'}_{safe(name_val)}"
    orig_path = dest / f"{stem}{path.suffix.lower()}"
    fixed_path = dest / f"{stem}_補正.jpg"
    json_path = dest / f"{stem}.json"
    shutil.copy2(path, orig_path)
    cv2.imencode(".jpg", fixed)[1].tofile(str(fixed_path))
    rec.update({
        "保存フォルダ": str(dest),
        "元画像パス": str(orig_path),
        "補正画像パス": str(fixed_path),
        "結果JSONパス": str(json_path),
    })
    json_path.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")

    csv_path = out / "results.csv"
    new = not csv_path.exists()
    with csv_path.open("a", newline="", encoding="utf-8-sig") as fp:
        w = csv.writer(fp)
        if new:
            w.writerow(["日時", "ファイル", "様式", "仕分け先", "項目", "要確認", "処理秒"])
        w.writerow([
            f"{datetime.now():%Y-%m-%d %H:%M:%S}", path.name, rec["様式"], rec["仕分け先"],
            json.dumps(values, ensure_ascii=False), json.dumps(issues, ensure_ascii=False), rec["処理秒"],
        ])
    return rec


def print_rec(rec: dict):
    print(f"\n=== {rec['file']}  ({rec['処理秒']}秒・{rec['補正']})")
    print(f"様式    : {rec['様式']}")
    print(f"保存先  : {rec['仕分け先']}")
    for k, v in rec["項目"].items():
        mark = f"  ← 要確認（{rec['要確認'][k]}）" if k in rec["要確認"] else ""
        rr = rec.get("読み直した欄", {}).get(k)
        note = f"  （読み直し：{rr['ページ全体']} → {rr['切り出し']}）" if rr and rr["ページ全体"] != rr["切り出し"] else ""
        print(f"  {k:<8}: {v}{mark}{note}")


def main():
    ap = argparse.ArgumentParser(description="申請書の読み取り＆仕分け（ローカルVLM）")
    ap.add_argument("input", help="画像ファイル")
    ap.add_argument("--model", default=os.environ.get("OCR_MODEL", "qwen3-vl:8b"))
    ap.add_argument("--out", default=str(BASE / "out"))
    ap.add_argument("--mode", choices=["reread", "page"], default="reread",
                    help="reread: 怪しい欄だけ切り出して読み直す（既定）／page: ページ全体の1回だけ")
    args = ap.parse_args()

    src = Path(args.input)
    if not src.is_file() or src.suffix.lower() not in IMAGE_EXTS:
        sys.exit("画像ファイルを1つ指定してください")
    forms = load_forms()
    out = Path(args.out)

    print(f"モデル: {args.model}")
    try:
        print_rec(process(src, args.model, out, forms, args.mode))
    except Exception as e:
        sys.exit(f"エラー: {e}")
    print(f"\n結果: {out}")


if __name__ == "__main__":
    main()
