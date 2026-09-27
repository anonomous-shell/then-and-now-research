# Then & Now Research - web app image (used by Railway, or any Docker host).

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DATA_DIR=/data \
    DATABASE_PATH=/data/research.db \
    UPLOAD_DIR=/data/uploads \
    PORT=8000

WORKDIR /app

# OpenCV (headless) needs glib at runtime.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY backend ./backend
COPY templates ./templates
COPY static ./static

# Face-verification models are baked into the image (~39 MB).
RUN python backend/setup_models.py

EXPOSE 8000

# One process on purpose: research jobs run as threads inside it, so
# progress, Retry and the watchdog need a single process. Threads serve
# the editors' page requests in parallel.
# "exec" makes gunicorn PID 1 so it receives Railway's stop signal.
CMD exec gunicorn --chdir backend --workers 1 --threads 16 --timeout 120 \
    --bind 0.0.0.0:${PORT} --access-logfile - main:app
