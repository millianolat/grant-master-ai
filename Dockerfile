FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY *.py *.json dashboard.html ./
RUN mkdir -p /data && useradd -u 10001 -m gm && chown gm:gm /data
USER gm
ENV GM_DATA=/data
CMD ["uvicorn","app:app","--host","0.0.0.0","--port","8080","--no-access-log","--workers","1"]
