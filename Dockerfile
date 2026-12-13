# 申請書の読み取り＆仕分けアプリ（Ollama はコンテナに入れず、ホストに入っているものを使う）
# x86_64（このPC）でも ARM64（DGX / GB10）でもそのままビルドできる
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONIOENCODING=utf-8 TZ=Asia/Tokyo
# tzdata: 申請日のチェックで「今日」を日本時間で判定するため
RUN apt-get update && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY read_forms.py .
COPY forms/fields.json forms/fields.json

ENTRYPOINT ["python", "read_forms.py"]
CMD ["/data/inbox", "--out", "/data/out"]
