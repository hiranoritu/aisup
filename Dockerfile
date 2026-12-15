# アプリ本体（サーバ）。サンドボックスは別イメージ（sandbox/）で、ホストの Docker から実行ごとに起動する。
FROM python:3.12-slim-bookworm
RUN apt-get update \
 && apt-get install -y --no-install-recommends docker.io sqlite3 ca-certificates \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY engine engine
COPY server server
COPY web web
COPY tasks tasks
COPY materials materials
COPY prompts prompts
COPY instruments instruments
COPY supports supports
COPY server_config.json .
# 動いているコードの版（論文に載せる版と一致させるため。deploy/setup_server.sh が git から渡す。server/version.py）
ARG APP_COMMIT=unknown
ARG APP_TAG=
ARG APP_DIRTY=
ENV APP_COMMIT=$APP_COMMIT APP_TAG=$APP_TAG APP_DIRTY=$APP_DIRTY
ENV PYTHONUNBUFFERED=1
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/healthz',timeout=4)"
CMD ["python", "-m", "server", "--config", "server_config.json", "--data", "/app/data", "--host", "0.0.0.0", "--port", "8000"]
