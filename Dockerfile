FROM python:3.13-slim

WORKDIR /app

RUN pip install --no-cache-dir "fastapi>=0.136.3" "uvicorn>=0.49.0" "mcp>=1.27.2"

COPY cleaning.py server.py index.html mcp_server.py config.example.json ./

ENV CLEANING_DATA_DIR=/data
ENV PYTHONUNBUFFERED=1

VOLUME ["/data"]
EXPOSE 7009

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:7009/api/config', timeout=3)" || exit 1

CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "7009"]
