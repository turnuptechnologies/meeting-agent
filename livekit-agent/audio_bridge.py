"""
Bridges PulseAudio <-> LiveKit room.

  Meet speaker out  → PulseAudio sink "virtual_speaker"
                    → its monitor source ("meet_loopback")
                    → published as a LiveKit audio track ("meet_audio")

  LiveKit room agent track → subscribed here
                          → written into PulseAudio sink "virtual_mic_sink"
                          → exposed as source "virtual_mic" → Meet's mic input

This is the trickiest piece. We use LiveKit's Python SDK to publish/consume
PCM frames at 48 kHz mono, and ffmpeg subprocesses to read/write PulseAudio.
"""

import asyncio
import logging
import os
import shlex
from typing import Optional

import numpy as np
from livekit import rtc

import audio_ws

log = logging.getLogger("audio_bridge")

SAMPLE_RATE = 48000
CHANNELS = 1
FRAME_MS = 20
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000  # 960
BYTES_PER_FRAME = FRAME_SAMPLES * 2  # int16 mono


class AudioBridge:
    def __init__(self) -> None:
        self.room: Optional[rtc.Room] = None
        self._mic_source: Optional[rtc.AudioSource] = None
        self._tasks: list[asyncio.Task] = []
        self._stop = asyncio.Event()
        self._capture_proc: Optional[asyncio.subprocess.Process] = None
        self._playback_proc: Optional[asyncio.subprocess.Process] = None

    async def start(self) -> None:
        # No-op for now; PulseAudio devices are created by entrypoint.sh.
        log.info("audio bridge ready")

    async def connect_livekit(self, url: str, token: str) -> None:
        self.room = rtc.Room()
        self.room.on("track_subscribed", self._on_track_subscribed)
        await self.room.connect(url, token)
        log.info("bridge connected to room %s", self.room.name)

        # Publish Meet audio (virtual_speaker.monitor) as a LiveKit track
        # Must be SOURCE_MICROPHONE so MultimodalAgent subscribes to it for input
        self._mic_source = rtc.AudioSource(SAMPLE_RATE, CHANNELS)
        track = rtc.LocalAudioTrack.create_audio_track("meet_audio", self._mic_source)
        await self.room.local_participant.publish_track(
            track,
            rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE),
        )
        log.info("published meet_audio track")

        self._tasks.append(asyncio.create_task(self._capture_meet_to_livekit()))

    async def _capture_meet_to_livekit(self) -> None:
        """Read PCM from PulseAudio source 'meet_loopback' and push into LiveKit."""
        cmd = (
            "ffmpeg -hide_banner -loglevel error "
            "-f pulse -i meet_loopback "
            f"-ac {CHANNELS} -ar {SAMPLE_RATE} -f s16le -"
        )
        log.info("capture cmd: %s", cmd)
        self._capture_proc = await asyncio.create_subprocess_exec(
            *shlex.split(cmd),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        assert self._capture_proc.stdout
        try:
            while not self._stop.is_set():
                chunk = await self._capture_proc.stdout.readexactly(BYTES_PER_FRAME)
                samples = np.frombuffer(chunk, dtype=np.int16)
                frame = rtc.AudioFrame.create(SAMPLE_RATE, CHANNELS, FRAME_SAMPLES)
                np.copyto(np.frombuffer(frame.data, dtype=np.int16), samples)
                if self._mic_source:
                    await self._mic_source.capture_frame(frame)
        except asyncio.IncompleteReadError:
            log.info("capture stream ended")
        except Exception:
            log.exception("capture loop crashed")

    def _on_track_subscribed(
        self,
        track: rtc.Track,
        publication: rtc.RemoteTrackPublication,
        participant: rtc.RemoteParticipant,
    ) -> None:
        if track.kind != rtc.TrackKind.KIND_AUDIO:
            return
        if participant.identity == "meet-bridge":
            return  # don't loop our own audio back
        log.info("subscribed to agent track from %s", participant.identity)
        self._tasks.append(asyncio.create_task(self._playback_loop(track)))

    async def _playback_loop(self, track: rtc.Track) -> None:
        """Take agent audio frames and broadcast them to Chrome via WebSocket.

        Chrome's injected JS receives the raw s16le PCM, plays it through an
        AudioContext → MediaStreamDestination, which Meet uses as the mic track.
        This completely bypasses PulseAudio for agent→Meet audio.
        """
        # Resample whatever the agent publishes to 48 kHz mono (Meet's expected rate)
        audio_stream = rtc.AudioStream(track, sample_rate=SAMPLE_RATE, num_channels=CHANNELS)
        frame_count = 0
        try:
            async for event in audio_stream:
                frame = event.frame
                await audio_ws.broadcast(bytes(frame.data))
                frame_count += 1
                if frame_count == 1:
                    log.info("first agent audio frame broadcast to Chrome WS clients")
        except Exception:
            log.exception("playback loop crashed")

    async def stop(self) -> None:
        self._stop.set()
        for p in (self._capture_proc, self._playback_proc):
            if p and p.returncode is None:
                try:
                    p.terminate()
                    await asyncio.wait_for(p.wait(), timeout=3)
                except Exception:
                    p.kill()
        for t in self._tasks:
            t.cancel()
        if self.room:
            await self.room.disconnect()
