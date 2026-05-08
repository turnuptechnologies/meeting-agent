FROM mcr.microsoft.com/playwright/python:v1.47.0-jammy

ENV DEBIAN_FRONTEND=noninteractive \
    PULSE_SERVER=unix:/tmp/pulse/native \
    PYTHONUNBUFFERED=1

# PulseAudio + ffmpeg for the virtual mic/speaker bridge.
# build-essential + python3-dev are needed so psutil (and any other C extensions)
# can compile from source on arm64 when no manylinux wheel matches.
RUN apt-get update && apt-get install -y --no-install-recommends \
        pulseaudio \
        pulseaudio-utils \
        ffmpeg \
        xvfb \
        dbus-x11 \
        ca-certificates \
        build-essential \
        python3-dev \
        libasound2-plugins \
    && rm -rf /var/lib/apt/lists/*

# Route ALSA → PulseAudio so Chrome's ALSA audio backend uses our virtual devices
RUN printf 'pcm.!default { type pulse }\nctl.!default { type pulse }\n' > /etc/asound.conf

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Entrypoint: start PulseAudio, set up virtual devices, then launch FastAPI.
RUN chmod +x /app/entrypoint.sh
EXPOSE 8080
ENTRYPOINT ["/app/entrypoint.sh"]
