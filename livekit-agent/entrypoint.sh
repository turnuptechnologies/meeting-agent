#!/usr/bin/env bash
set -uo pipefail

# In MOCK_MODE we don't need PulseAudio or Xvfb — uvicorn alone is enough
# to validate the n8n <-> agent <-> n8n round-trip.
case "${MOCK_MODE:-false}" in
  1|true|TRUE|yes|YES)
    echo "[entrypoint] MOCK_MODE=true → skipping PulseAudio/Xvfb"
    unset PULSE_SERVER
    exec uvicorn server:app --host 0.0.0.0 --port "${AGENT_PORT:-8080}"
    ;;
esac

# --- Real-meeting mode: bring up audio + virtual display ---

# pulseaudio refuses to autospawn when PULSE_SERVER is preset; clear it for
# the launch, then put it back so child processes find the socket.
PULSE_SERVER_SAVED="${PULSE_SERVER:-}"
unset PULSE_SERVER

mkdir -p /tmp/pulse

pulseaudio --kill 2>/dev/null || true

# Try to start in user-mode first (preferred). If that fails (e.g. running
# as root in some Docker setups), fall back to --system mode which allows
# root and is OK for a single-user container.
# Use 48000 Hz everywhere to match WebRTC and avoid resampling artifacts
mkdir -p /etc/pulse
echo "default-sample-rate = 48000" > /etc/pulse/daemon.conf
echo "alternate-sample-rate = 44100" >> /etc/pulse/daemon.conf

if ! pulseaudio --start --exit-idle-time=-1 \
      --load="module-native-protocol-unix socket=/tmp/pulse/native auth-anonymous=1" \
      --load="module-null-sink sink_name=virtual_speaker rate=48000 channels=1 sink_properties=device.description=virtual_speaker" \
      --load="module-null-sink sink_name=virtual_mic_sink rate=48000 channels=1 sink_properties=device.description=virtual_mic_sink" \
      --load="module-remap-source master=virtual_mic_sink.monitor source_name=virtual_mic source_properties=device.description=virtual_mic" \
      --load="module-virtual-source source_name=meet_loopback master=virtual_speaker.monitor"; then
  echo "[entrypoint] user-mode pulseaudio failed; trying --system"
  pulseaudio --system --disallow-exit --exit-idle-time=-1 \
    --load="module-native-protocol-unix socket=/tmp/pulse/native auth-anonymous=1" \
    --load="module-null-sink sink_name=virtual_speaker rate=48000 channels=1 sink_properties=device.description=virtual_speaker" \
    --load="module-null-sink sink_name=virtual_mic_sink rate=48000 channels=1 sink_properties=device.description=virtual_mic_sink" \
    --load="module-remap-source master=virtual_mic_sink.monitor source_name=virtual_mic source_properties=device.description=virtual_mic" \
    --load="module-virtual-source source_name=meet_loopback master=virtual_speaker.monitor" &
  sleep 2
fi

# Restore PULSE_SERVER so Python/ffmpeg find the right socket
export PULSE_SERVER="${PULSE_SERVER_SAVED:-unix:/tmp/pulse/native}"

# Set default PulseAudio source/sink so Chrome picks up the right devices:
#   - Mic in Meet  ← virtual_mic  (contains agent speech from virtual_mic_sink)
#   - Speaker out  → virtual_speaker (captured via meet_loopback into LiveKit)
sleep 1
pactl set-default-source virtual_mic   || true
pactl set-default-sink   virtual_speaker || true

# Set volumes to 100% so agent audio is loud enough for Meet
pactl set-sink-volume   virtual_speaker  100% || true
pactl set-sink-volume   virtual_mic_sink 100% || true
pactl set-source-volume virtual_mic      100% || true

# Export PULSE_SOURCE/SINK so child processes (Chrome, ffmpeg) use the right devices
export PULSE_SOURCE=virtual_mic
export PULSE_SINK=virtual_speaker

# Best-effort device dump (won't fail boot if pulseaudio is sulking)
pactl list short sinks   || true
pactl list short sources || true

# Virtual display for headless Chrome
Xvfb :99 -screen 0 1280x720x24 &
export DISPLAY=:99

exec uvicorn server:app --host 0.0.0.0 --port "${AGENT_PORT:-8080}"
