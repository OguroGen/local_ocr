"""
申請書の読み取り＆仕分け（Streamlit 画面）

  docker compose up
  ブラウザで http://localhost:8501
"""

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

import streamlit as st

from read_forms import (
    BASE,
    IMAGE_EXTS,
    OLLAMA_HOST,
    check,
    find_form,
    load_forms,
    process,
    reread_one_field,
    save_correction,
)

OUT_DIR = Path(os.environ.get("OCR_OUT", str(BASE / "out")))
UPLOAD_DIR = OUT_DIR / "_uploads"
DEFAULT_MODEL = os.environ.get("OCR_MODEL", "qwen3-vl:8b")
IMAGE_TYPES = [ext.lstrip(".") for ext in sorted(IMAGE_EXTS)]
STEPS = [
    ("upload", "アップロード"),
    ("read", "読む"),
    ("confirm", "確認する"),
    ("sort", "仕分ける"),
]
READ_STEPS = [
    ("deskew", "傾きを直す"),
    ("classify", "様式を判定する"),
    ("extract", "欄を読む"),
    ("save", "申請書名のフォルダへ仕分ける"),
]


def ollama_models() -> list[str] | None:
    """Ollama に載っているモデル名。つながなければ None"""
    try:
        with urllib.request.urlopen(OLLAMA_HOST + "/api/tags", timeout=3) as r:
            data = r.read()
        names = [m.get("name", "") for m in json.loads(data).get("models", [])]
        return [n for n in names if n]
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return None


def save_upload(uploaded) -> Path:
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    suffix = Path(uploaded.name).suffix.lower() or ".png"
    dest = UPLOAD_DIR / Path(uploaded.name).name
    if dest.suffix.lower() not in IMAGE_EXTS:
        dest = dest.with_suffix(suffix)
    dest.write_bytes(uploaded.getbuffer())
    return dest


def field_widget_key(key: str) -> str:
    return f"field_{key}"


def init_field_state(rec: dict):
    for key, value in (rec.get("項目") or {}).items():
        st.session_state[field_widget_key(key)] = value


def current_values(rec: dict) -> dict:
    values = {}
    for key in (rec.get("項目") or {}):
        values[key] = st.session_state.get(field_widget_key(key), rec["項目"].get(key, ""))
    return values


def apply_reread(key: str):
    rec = st.session_state.rec or {}
    forms = load_forms()
    form = find_form(forms, rec)
    fixed = rec.get("補正画像パス")
    if not form or not fixed or not Path(fixed).exists():
        st.session_state.reread_note[key] = "読み直せませんでした"
        return
    old = st.session_state.get(field_widget_key(key), "")
    new = reread_one_field(st.session_state.model, Path(fixed), form, key)
    if new:
        st.session_state[field_widget_key(key)] = new
        rec.setdefault("項目", {})[key] = new
        st.session_state.reread_note[key] = f"{old or '（空）'} → {new}"
    else:
        st.session_state.reread_note[key] = "読み直せませんでした"
    rec["要確認"] = check(form, current_values(rec))
    st.session_state.rec = rec


def reset_to_upload():
    rec = st.session_state.get("rec") or {}
    for key in (rec.get("項目") or {}):
        st.session_state.pop(field_widget_key(key), None)
    st.session_state.stage = "upload"
    st.session_state.rec = None
    st.session_state.upload_path = None
    st.session_state.error = None
    st.session_state.reread_note = {}
    st.session_state.show_original = False
    st.session_state.pending_reread = None


def render_steps(current: str):
    labels = []
    reached = True
    for key, label in STEPS:
        if key == current:
            labels.append(f"**{label}**")
            reached = False
        elif reached:
            labels.append(label)
        else:
            labels.append(f"<span style='color:#8a8178'>{label}</span>")
    st.markdown("　→　".join(labels), unsafe_allow_html=True)


def render_read_steps(done: set[str], current: str | None):
    for key, label in READ_STEPS:
        if key in done:
            st.markdown(f"✓　{label}")
        elif key == current:
            st.markdown(f"**▶　{label}**")
        else:
            st.markdown(f"<span style='color:#8a8178'>　{label}</span>", unsafe_allow_html=True)


def deskewed(rec: dict) -> bool:
    return rec.get("補正") == "四隅マーカーで補正"


st.set_page_config(page_title="みほん市　申請書受付", layout="wide")
st.markdown(
    """
    <style>
      h1 { font-size: 1.8rem !important; line-height: 1.3 !important; }
      div[data-testid="stFileUploader"] { padding: 0.4rem 0 0.8rem; }
    </style>
    """,
    unsafe_allow_html=True,
)
st.title("みほん市　申請書受付")
st.caption("このPC内で処理しています。手書きの申請書を1枚ずつ読み取り、申請書ごとのフォルダへ仕分けます。")
st.caption("この用紙はAI-OCRの動作検証用に作成した架空の様式です。")

if "stage" not in st.session_state:
    st.session_state.stage = "upload"
if "rec" not in st.session_state:
    st.session_state.rec = None
if "upload_path" not in st.session_state:
    st.session_state.upload_path = None
if "error" not in st.session_state:
    st.session_state.error = None
if "reread_note" not in st.session_state:
    st.session_state.reread_note = {}
if "show_original" not in st.session_state:
    st.session_state.show_original = False
if "pending_reread" not in st.session_state:
    st.session_state.pending_reread = None
if "model" not in st.session_state:
    st.session_state.model = DEFAULT_MODEL
if "mode" not in st.session_state:
    st.session_state.mode = "reread"

forms = load_forms()
models = ollama_models()
render_steps(st.session_state.stage)
st.divider()

if st.session_state.error:
    st.error(st.session_state.error)

# ----- 1. アップロード -----
if st.session_state.stage == "upload":
    uploaded = st.file_uploader(
        "申請書の画像を1枚選んでください",
        type=IMAGE_TYPES,
        accept_multiple_files=False,
    )
    if uploaded:
        st.image(uploaded, caption=uploaded.name, width="stretch")

    with st.expander("詳細設定"):
        if models is None:
            st.error("読み取りの準備ができていません")
            model = DEFAULT_MODEL
        else:
            options = models if models else [DEFAULT_MODEL]
            index = options.index(st.session_state.model) if st.session_state.model in options else 0
            model = st.selectbox("モデル", options, index=index)
        mode_label = st.radio(
            "読み取り方",
            ["怪しい欄だけ読み直す", "ページ全体を1回だけ読む"],
            index=0 if st.session_state.mode == "reread" else 1,
        )
        st.session_state.model = model
        st.session_state.mode = "reread" if mode_label.startswith("怪しい") else "page"

    if models is None:
        st.warning("読み取りの準備ができていません")

    if st.button("読み取る", type="primary", disabled=uploaded is None or models is None):
        st.session_state.upload_path = str(save_upload(uploaded))
        st.session_state.stage = "read"
        st.session_state.error = None
        st.rerun()

# ----- 2. 読む -----
elif st.session_state.stage == "read":
    path = Path(st.session_state.upload_path or "")
    left, right = st.columns([1, 1.1])
    with left:
        if path.exists():
            st.image(str(path), caption="読み取り中の申請書", width="stretch")
    with right:
        st.subheader("読み取っています")
        step_box = st.empty()
        progress = {"done": set(), "current": "deskew"}

        def on_step(name: str):
            if progress["current"]:
                progress["done"].add(progress["current"])
            progress["current"] = name
            with step_box.container():
                render_read_steps(progress["done"], progress["current"])

        with step_box.container():
            render_read_steps(progress["done"], progress["current"])
        try:
            rec = process(
                path,
                st.session_state.model,
                OUT_DIR,
                forms,
                st.session_state.mode,
                on_step=on_step,
            )
            progress["done"].update(key for key, _ in READ_STEPS)
            with step_box.container():
                render_read_steps(progress["done"], None)
            st.session_state.rec = rec
            st.session_state.reread_note = {}
            st.session_state.show_original = False
            init_field_state(rec)
            st.session_state.stage = "confirm"
            st.rerun()
        except Exception as e:
            st.session_state.error = f"読み取りに失敗しました：{e}"
            st.session_state.stage = "upload"
            st.rerun()

# ----- 3. 確認する -----
elif st.session_state.stage == "confirm":
    rec = st.session_state.rec or {}
    form = find_form(forms, rec)
    pending = st.session_state.pending_reread
    if pending:
        with st.spinner(f"{pending} を読み直しています…"):
            apply_reread(pending)
        st.session_state.pending_reread = None
        st.rerun()
    rec = st.session_state.rec or {}
    form = find_form(forms, rec)
    issues = rec.get("要確認") or {}
    orig = rec.get("元画像パス")
    fixed = rec.get("補正画像パス")
    can_reread = bool(form) and deskewed(rec) and fixed and Path(fixed).exists()

    left, right = st.columns([1, 1.2])
    with left:
        show_original = st.toggle("元画像を見る", value=st.session_state.show_original)
        st.session_state.show_original = show_original
        image_path = orig if show_original else (fixed or orig)
        if image_path and Path(image_path).exists():
            st.image(image_path, caption="元画像" if show_original else "補正後", width="stretch")
    with right:
        st.markdown(f"**様式**　{rec.get('様式', '')}")
        st.markdown(f"**保存先**　{rec.get('仕分け先', '')}")
        values = rec.get("項目") or {}
        if not values:
            st.warning("様式を判定できなかったため、項目は読んでいません。")
        else:
            if not can_reread:
                st.info("画像の傾きを直せなかったため、この欄だけ読み直せません。値は手で直せます。")
            field_map = {f["key"]: f for f in (form["fields"] if form else [])}
            for key in values:
                reason = issues.get(key)
                field = field_map.get(key, {})
                label = f"{key}（要確認：{reason}）" if reason else key
                row = st.columns([3.2, 1])
                with row[0]:
                    if field.get("type") == "choice":
                        options = list(field.get("options") or [])
                        current = st.session_state.get(field_widget_key(key), values.get(key, ""))
                        if current and current not in options:
                            options = [current] + options
                        if "未選択" not in options:
                            options.append("未選択")
                        if current not in options:
                            current = options[0]
                        st.selectbox(label, options, index=options.index(current), key=field_widget_key(key))
                    else:
                        st.text_input(label, key=field_widget_key(key))
                    note = (st.session_state.reread_note or {}).get(key)
                    if note:
                        st.caption(note)
                with row[1]:
                    st.write("")
                    if can_reread:
                        if st.button("再度読み込む", key=f"reread_{key}"):
                            st.session_state.pending_reread = key
                            st.rerun()

        if st.button("この内容で確定", type="primary"):
            if form and values:
                rec = save_correction(rec, current_values(rec), forms, OUT_DIR)
                st.session_state.rec = rec
            st.session_state.stage = "sort"
            st.rerun()

# ----- 4. 仕分ける -----
elif st.session_state.stage == "sort":
    rec = st.session_state.rec or {}
    values = rec.get("項目") or {}
    name = next((values[k] for k in values if "氏名" in k), "")
    dest = rec.get("仕分け先", "要確認")
    st.success(f"{dest}へ仕分けました")
    st.markdown(f"**様式**　{rec.get('様式', '')}")
    if name:
        st.markdown(f"**氏名**　{name}")
    st.caption("結果を保存しました")
    csv_path = OUT_DIR / "results.csv"
    if csv_path.exists():
        st.download_button(
            "結果CSVをダウンロード",
            data=csv_path.read_bytes(),
            file_name="results.csv",
            mime="text/csv",
        )
    if st.button("次の申請書", type="primary"):
        reset_to_upload()
        st.rerun()
