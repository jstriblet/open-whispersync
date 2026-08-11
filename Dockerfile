# whispersync — forced-alignment toolchain (aeneas + espeak + ffmpeg) + FastAPI service
# Python 3.8 / Debian bullseye chosen deliberately: aeneas 1.7.3.75 (2017, last release)
# breaks on Python 3.10+ (collections.MutableSequence removed). 3.8 keeps it happy.
FROM python:3.8-slim-bullseye

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

# System deps: ffmpeg/ffprobe for audio, espeak (classic, aeneas default TTS) +
# espeak-ng, build tooling for aeneas' C extensions (cdtw/cmfcc/cew).
# NOTE: no `rm` cleanup here by house rule; `apt-get clean` drops the archive cache
# without invoking a delete primitive.
RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg \
        espeak espeak-data libespeak-dev \
        espeak-ng espeak-ng-data \
        build-essential python3-dev pkg-config \
        libsndfile1 wget ca-certificates \
    && apt-get clean

# numpy must exist before aeneas builds (its setup.py imports numpy). Pin to the last
# 3.8-compatible line.
RUN pip install --no-cache-dir numpy==1.24.4

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

WORKDIR /app
COPY src/ /app/src/
COPY web/ /app/web/

EXPOSE 3005

# Default: run the web/API service. The one-time build job is launched via
# `docker exec` / `python -m src.build_map` so it can run detached in the background.
CMD ["uvicorn", "src.service:app", "--host", "0.0.0.0", "--port", "3005"]
