# 申請書の読み取り＆仕分けデモ（完全ローカル）

市民が手書きした申請書の写真・スキャン画像を、**ネットに出さずに**読み取り、申請書名のフォルダへ仕分けるデモです。
読み取りには、手元のPCで動く画像対応AI（Ollama ＋ qwen3-vl）を使います。

## 中身

| ファイル | 内容 |
|---|---|
| `app.py` | ブラウザで使う画面（Streamlit） |
| `read_forms.py` | 読み取り＆仕分けの本体 |
| `forms/fields.json` | 様式の定義（タイトル・読み取る欄と、補正後画像上の位置） |
| `forms/test_forms.pdf` | 印刷して手書きするテスト用の架空様式（みほん市） |
| `forms/test_forms.html` | 上のPDFの元 |
| `samples/` | コマンドで動作確認するための見本画像 |
| `out/` | 仕分け結果（申請書名ごとのフォルダ、`results.csv`）（Gitには入れない） |
| `Dockerfile` / `compose.yaml` | Docker で動かすための設定 |

## 処理の流れ

1. 四隅の■マーカーで、写真の傾きやゆがみを補正する
2. タイトルと様式番号を読んで、どの申請書かを判定する
3. 様式ごとの欄を読み取る
4. 形式をチェックし、怪しい欄に「要確認」の印を付ける（電話番号の桁数、ありえない年、申請日が今日から離れすぎ、など）
5. `fields.json` にある欄の位置で切り出し、チェック欄と「要確認」の欄を読み直す
6. `out/<申請書名>/` に元画像・補正画像・結果JSONを保存し、`results.csv` に1行追加する
7. 画面では読み取った値を直し、欄ごとに「再度読み込む」でその欄だけ読み直し、「この内容で確定」で JSON と CSV に書き戻せる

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

### 画面で使う

```bash
docker compose up --build
```

このPCでは [http://localhost:8501](http://localhost:8501) を開きます。同じネットワークの別PCからは `http://<このPCのIP>:8501` を開きます。Windows のファイアウォールが 8501 番を止めることがあります。

- ブラウザから申請書の画像を1枚アップロードして読み取ります
- 結果は画面に出ると同時に、`out/<申請書名>/` にも保存されます
- 読み取り値は画面上で修正でき、欄ごとに「再度読み込む」でその欄だけ読み直せます。「この内容で確定」で JSON と `results.csv` に反映されます
- モデルを変える：画面の詳細設定、または `OCR_MODEL=qwen3-vl:32b docker compose up --build`（先に `ollama pull` しておく）
- 止めるときは、実行したターミナルで `Ctrl + C`

### コマンドだけで動かす

画面を使わず、画像ファイルを1つ指定して処理することもできます。

```bash
docker compose run --rm app python read_forms.py /app/samples/sample_F01_scan.jpg --out /data/out
```

- ページ全体の1回読みだけにする：`--mode page` を付ける
- モデルの取得が済めば、ネットを切っても動きます。

## Docker を使わずに直接動かす

Python 3.10 以降で：

```
pip install -r requirements.txt
streamlit run app.py
```

コマンドだけで動かす場合：

```
python read_forms.py samples/sample_F01_scan.jpg --out out
```
