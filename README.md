# 申請書の読み取り＆仕分けデモ（完全ローカル）

市民が手書きした申請書の写真・スキャン画像を、**ネットに出さずに**読み取り、様式ごとに担当課のフォルダへ仕分けるデモです。
読み取りには、手元のPCで動く画像対応AI（Ollama ＋ qwen3-vl）を使います。

## 中身

| ファイル | 内容 |
|---|---|
| `read_forms.py` | 読み取り＆仕分けの本体 |
| `forms/fields.json` | 様式の定義（タイトル・仕分け先・読み取る欄） |
| `forms/test_forms.pdf` | 印刷して手書きするテスト用の架空様式（みほん市・4種類） |
| `forms/test_forms.html` | 上のPDFの元 |
| `samples/` | 動作確認用の見本画像（フォントで記入した合成画像） |
| `inbox/` | 読み取りたい画像を入れるフォルダ（Gitには入れない） |
| `out/` | 仕分け結果（担当課ごとのフォルダ、`results.csv`）（Gitには入れない） |
| `Dockerfile` / `compose.yaml` | Docker で動かすための設定 |

## 処理の流れ

1. 四隅の■マーカーで、写真の傾きやゆがみを補正する
2. タイトルと様式番号を読んで、どの申請書かを判定する
3. 様式ごとの欄を読み取る
4. 形式をチェックし、怪しい欄に「要確認」の印を付ける（電話番号の桁数、ありえない年、申請日が今日から離れすぎ、など）
5. ○で囲む欄と「要確認」の欄だけを切り出して読み直す
6. `out/<担当課>/` に元画像・補正画像・結果JSONを保存し、`results.csv` に1行追加する

## Docker で動かす（GB10 など）

前提：Docker と NVIDIA Container Toolkit が入っていること（DGX OS には最初から入っています）。

```bash
# 1. Ollama を起動
docker compose up -d ollama

# 2. モデルを取得（初回だけ。ここだけネットが必要）
docker compose exec ollama ollama pull qwen3-vl:8b

# 3. inbox/ の画像を読み取り＆仕分け（結果は out/ に出る）
docker compose run --rm app
```

- モデルを変える：`OCR_MODEL=qwen3-vl:32b docker compose run --rm app`（先に `ollama pull` しておく）
- ページ全体の1回読みだけにする：`docker compose run --rm app /data/inbox --out /data/out --mode page`
- モデルの取得が済めば、ネットを切っても動きます。

## このPC（Windows）で、すでに入っている Ollama を使う

Ollama のコンテナを使わず、Windows で動いている Ollama にアプリのコンテナからつなぐ方法です（モデルの再ダウンロードが不要）。

```powershell
$env:OLLAMA_HOST = "http://host.docker.internal:11434"; docker compose run --rm --no-deps app
```

Docker を使わずに直接動かす場合（Python 3.10 以降）：

```powershell
pip install -r requirements.txt
python read_forms.py inbox --out out
```
