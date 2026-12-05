# MaraToma em container (servidor de casa). Só Python, sem bibliotecas extras.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app
COPY server ./server
COPY web ./web

# Banco, capas e backups ficam em /data (volume do compose).
VOLUME ["/data"]
EXPOSE 8765

HEALTHCHECK --interval=60s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/api/health', timeout=4)"

CMD ["python", "server/app.py", "--host", "0.0.0.0", "--port", "8765", \
     "--data-dir", "/data", "--no-browser", "--no-seed"]
