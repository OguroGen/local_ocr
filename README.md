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

## Docker で動かす

アプリだけをコンテナに入れます。**Ollama はコンテナに入れず、PC に直接インストールしたものを使います**（このPCでも GB10 でも同じ）。

### 準備（初回だけ）

1. Ollama を PC にインストールし、モデルを取得する（ここだけネットが必要）
   ```
   ollama pull qwen3-vl:8b
   ```
2. GB10（Linux）の場合だけ：Ollama は初期設定では自分自身（127.0.0.1）からの接続しか受け付けないため、コンテナから届くように設定を変える
   ```bash
   sudo systemctl edit ollama
   #   [Service]
   #   Environment="OLLAMA_HOST=0.0.0.0"
   sudo systemctl restart ollama
   ```
   ※ 0.0.0.0 にすると同じネットワークの他の機器からも Ollama に接続できるようになります。デモ会場のネットワークにつなぐ場合は、ファイアウォールで 11434 番ポートを閉じてください。

### 実行

```bash
docker compose run --rm app
```

`inbox/` の画像を読み取り、結果を `out/` に出します。

- モデルを変える：`OCR_MODEL=qwen3-vl:32b docker compose run --rm app`（先に `ollama pull` しておく）
- ページ全体の1回読みだけにする：`docker compose run --rm app /data/inbox --out /data/out --mode page`
- モデルの取得が済めば、ネットを切っても動きます。

## Docker を使わずに直接動かす

Python 3.10 以降で：

```
pip install -r requirements.txt
python read_forms.py inbox --out out
```
