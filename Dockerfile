FROM python:3.13-alpine
RUN pip install --no-cache-dir pyftpdlib==2.2.0
COPY ps5_save_sync.py /app/
ENV PS5_SAVE_SYNC_CONFIG=/config.json
CMD ["python", "-u", "/app/ps5_save_sync.py", "receive"]
