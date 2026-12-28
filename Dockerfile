FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Manila \
    HEARTBEAT_FILE=/tmp/heartbeat

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends tzdata \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Run as UID 3000, matching your TrueNAS user (UID 3000 by default), so the bind-mounted data/ stays writable.
RUN groupadd --gid 3000 fleet \
    && useradd --uid 3000 --gid 3000 --no-create-home --shell /usr/sbin/nologin fleet \
    && mkdir -p /app/data/memory \
    && chown -R 3000:3000 /app

USER 3000:3000

VOLUME ["/app/data"]

HEALTHCHECK --interval=60s --timeout=10s --start-period=60s --retries=3 \
    CMD python -c "import os,sys,time; p=os.environ.get('HEARTBEAT_FILE','/tmp/heartbeat'); sys.exit(0 if os.path.exists(p) and time.time()-os.path.getmtime(p) < 120 else 1)"

CMD ["python", "main.py"]
