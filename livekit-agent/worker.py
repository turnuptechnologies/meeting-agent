"""
Per-meeting worker. Coordinates the browser, the audio bridge, and the agent.
Each piece is async; we run them concurrently and tear down cleanly when the
meeting ends (host removes bot, everyone leaves, or we hit a hard cap).
"""

import asyncio
import logging
import os
import time
import uuid
from typing import Any, Dict, List

from livekit import api as lkapi

from agent import run_realtime_agent
from audio_bridge import AudioBridge
from meet_bot import MeetBot

log = logging.getLogger("worker")

LIVEKIT_URL = os.getenv("LIVEKIT_URL")
LIVEKIT_API_KEY = os.getenv("LIVEKIT_API_KEY")
LIVEKIT_API_SECRET = os.getenv("LIVEKIT_API_SECRET")
BOT_NAME = os.getenv("AGENT_BOT_NAME", "Social Media Manager")
HARD_CAP_SECONDS = int(os.getenv("MEETING_HARD_CAP_SECONDS", "5400"))  # 90 min


def _make_token(room: str, identity: str) -> str:
    grant = lkapi.VideoGrants(
        room_join=True,
        room=room,
        can_publish=True,
        can_subscribe=True,
        can_publish_data=True,
    )
    token = (
        lkapi.AccessToken(LIVEKIT_API_KEY, LIVEKIT_API_SECRET)
        .with_identity(identity)
        .with_name(identity)
        .with_grants(grant)
    )
    return token.to_jwt()


async def run_meeting_worker(job_id: str, dispatch: Dict[str, Any]) -> Dict[str, Any]:
    room_name = f"meeting-{uuid.uuid4().hex[:10]}"
    log.info("[%s] livekit room=%s", job_id, room_name)

    transcript: List[Dict[str, str]] = []
    qa: List[Dict[str, str]] = []

    bridge = AudioBridge()
    meet_bot = MeetBot(meet_url=dispatch["meet_url"], display_name=BOT_NAME)

    bridge_token = _make_token(room_name, "meet-bridge")
    agent_token = _make_token(room_name, "agent")

    started = time.time()
    cap = HARD_CAP_SECONDS

    async def _cap_timer():
        await asyncio.sleep(cap)
        log.warning("[%s] hit hard cap, ending meeting", job_id)
        meet_bot.request_stop()

    cap_task = asyncio.create_task(_cap_timer())

    try:
        # 1) Bring up audio devices and join Meet
        await bridge.start()
        await meet_bot.start()

        # 2) Wait until admitted (Meet host clicks "Admit") or pre-admitted
        admitted = await meet_bot.wait_for_admit(timeout=180)
        if not admitted:
            raise RuntimeError("Bot was not admitted to the meeting within 3 minutes")
        log.info("[%s] admitted to Meet", job_id)

        # Ensure mic is active — Meet may have muted it during the green-room phase
        await meet_bot.unmute_mic()

        # Diagnostic: log which PulseAudio source Chrome is reading from
        try:
            import subprocess
            r1 = subprocess.run(["pactl", "list", "source-outputs", "short"], capture_output=True, text=True, timeout=5)
            r2 = subprocess.run(["pactl", "list", "clients", "short"], capture_output=True, text=True, timeout=5)
            r3 = subprocess.run(["pactl", "list", "short", "sources"], capture_output=True, text=True, timeout=5)
            log.info("[pactl] source-outputs: %s", r1.stdout.strip() or "(none)")
            log.info("[pactl] clients: %s", r2.stdout.strip() or "(none)")
            log.info("[pactl] sources: %s", r3.stdout.strip() or "(none)")
        except Exception as e:
            log.warning("[pactl] check failed: %s", e)

        # 3) Connect bridge to LiveKit (publishes Meet audio + plays agent audio into Meet)
        await bridge.connect_livekit(url=LIVEKIT_URL, token=bridge_token)

        # 4) Run the agent in the same room. It returns a transcript + Q&A summary.
        agent_result = await run_realtime_agent(
            url=LIVEKIT_URL,
            token=agent_token,
            questions=dispatch.get("questions", []),
            meeting_title=dispatch.get("meeting_title", "Meeting"),
            stop_event=meet_bot.stop_event,
        )
        transcript = agent_result.get("transcript", [])
        qa = agent_result.get("qa", [])

    finally:
        cap_task.cancel()
        await meet_bot.stop()
        await bridge.stop()

    duration_s = int(time.time() - started)
    log.info("[%s] done in %ss, %s qa pairs", job_id, duration_s, len(qa))

    return {
        "ok": True,
        "duration_seconds": duration_s,
        "transcript": transcript,
        "qa": qa,
        "summary": _short_summary(qa),
    }


def _short_summary(qa: List[Dict[str, str]]) -> str:
    if not qa:
        return "No questions were answered during the meeting."
    bits = [f"- {item['question']}: {item['answer'][:120]}" for item in qa[:8]]
    return "Top answers:\n" + "\n".join(bits)
