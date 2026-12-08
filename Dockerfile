# NordikRE · TITAN server tunggal (WebSocket + panel + /ping) dalam satu layanan
FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends stockfish ca-certificates \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
RUN pip install --no-cache-dir "uvicorn>=0.30" "starlette>=0.37" "websockets>=13"

COPY titan_server.py ./
COPY public ./public
COPY cert.pem key.pem ./

# Platform (Render/Koyeb) menyuntik PORT sendiri; TLS diurus platform -> USE_TLS=0.
ENV HOST=0.0.0.0 \
    USE_TLS=0 \
    DB_PATH=/data/nordikre.db \
    NORDIKRE_RECOVERY=NordikRE-RECOVERY-2026-b7f1c9 \
    MOVETIME_MS=300

EXPOSE 8769
CMD ["python3", "titan_server.py"]
