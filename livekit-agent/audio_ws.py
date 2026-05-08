"""
Shared state for the in-process WebSocket audio broadcast.

audio_bridge._playback_loop calls broadcast() to send PCM frames to
every Chrome browser tab that has connected to /ws/audio.
"""

from __future__ import annotations

import logging
from typing import Set

from fastapi import WebSocket

log = logging.getLogger("audio_ws")

_clients: Set[WebSocket] = set()


def register(ws: WebSocket) -> None:
    _clients.add(ws)
    log.info("audio WS client connected (%d total)", len(_clients))


def unregister(ws: WebSocket) -> None:
    _clients.discard(ws)
    log.info("audio WS client disconnected (%d total)", len(_clients))


async def broadcast(data: bytes) -> None:
    """Send raw PCM bytes to all connected Chrome tabs."""
    global _clients
    dead: Set[WebSocket] = set()
    for ws in list(_clients):  # snapshot to avoid concurrent-modification
        try:
            await ws.send_bytes(data)
        except Exception:
            dead.add(ws)
    if dead:
        _clients -= dead
