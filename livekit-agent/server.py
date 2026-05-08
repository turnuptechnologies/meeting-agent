"""
FastAPI orchestrator. n8n calls POST /dispatch when a meeting is about to start.
Each dispatch spawns a worker process that:
  1. Joins the Google Meet via Playwright (meet_bot.py)
  2. Bridges audio between Meet and a LiveKit room (audio_bridge.py)
  3. Runs the OpenAI Realtime agent in that room (agent.py)
  4. POSTs the final transcript + Q&A to the n8n callback URL
"""

import asyncio
import logging
import os
import uuid
from contextlib import asynccontextmanager
from typing import List, Optional

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

import audio_ws
from worker import run_meeting_worker

load_dotenv()

MOCK_MODE = os.getenv("MOCK_MODE", "false").lower() in ("1", "true", "yes")


async def _mock_meeting(dispatch: dict) -> dict:
    """Pretend to run a meeting — useful for end-to-end loop testing on Mac."""
    await asyncio.sleep(2)
    qa = [
        {"question": q, "answer": f"(mock answer to: {q})"}
        for q in dispatch.get("questions", [])
    ]
    return {
        "ok": True,
        "duration_seconds": 2,
        "transcript": [
            {"ts": "00:00:01", "speaker": "agent", "text": "Hello! (mock)"},
            {"ts": "00:00:02", "speaker": "participant", "text": "Hi back. (mock)"},
        ],
        "qa": qa,
        "summary": "Mock run — dispatch loop verified end-to-end.",
    }

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
log = logging.getLogger("server")

WEBHOOK_SECRET = os.getenv("N8N_WEBHOOK_SECRET", "")
ACTIVE_JOBS: dict[str, asyncio.Task] = {}


class DispatchRequest(BaseModel):
    event_id: str
    meeting_title: str
    meet_url: str
    start: Optional[str] = None
    end: Optional[str] = None
    organizer: Optional[str] = None
    attendees: List[str] = Field(default_factory=list)
    questions: List[str] = Field(default_factory=list)
    callback_url: str


@asynccontextmanager
async def lifespan(app: FastAPI):
    log.info("agent service ready")
    yield
    for t in list(ACTIVE_JOBS.values()):
        t.cancel()


app = FastAPI(lifespan=lifespan)


@app.get("/health")
async def health():
    return {"status": "ok", "active_jobs": len(ACTIVE_JOBS)}


@app.websocket("/ws/audio")
async def ws_audio(ws: WebSocket):
    """Browser connects here to receive agent PCM audio frames in real-time."""
    await ws.accept()
    audio_ws.register(ws)
    try:
        # Keep connection alive; browser doesn't need to send anything
        while True:
            await ws.receive_text()
    except (WebSocketDisconnect, Exception):
        pass
    finally:
        audio_ws.unregister(ws)


@app.post("/dispatch")
async def dispatch(req: DispatchRequest, x_webhook_secret: str = Header(default="")):
    if WEBHOOK_SECRET and x_webhook_secret != WEBHOOK_SECRET:
        raise HTTPException(status_code=401, detail="invalid secret")
    if req.event_id in ACTIVE_JOBS:
        return {"status": "already_running", "event_id": req.event_id}

    job_id = f"{req.event_id}-{uuid.uuid4().hex[:6]}"
    log.info("dispatching meeting %s (%s)", job_id, req.meeting_title)

    task = asyncio.create_task(_run_and_callback(job_id, req))
    ACTIVE_JOBS[req.event_id] = task
    task.add_done_callback(lambda _t, eid=req.event_id: ACTIVE_JOBS.pop(eid, None))
    return {"status": "dispatched", "job_id": job_id}


async def _run_and_callback(job_id: str, req: DispatchRequest) -> None:
    try:
        if MOCK_MODE:
            log.info("[%s] MOCK_MODE enabled — skipping browser/agent", job_id)
            result = await _mock_meeting(req.model_dump())
        else:
            result = await run_meeting_worker(job_id=job_id, dispatch=req.model_dump())
    except Exception as exc:
        log.exception("worker failed for %s", job_id)
        result = {
            "ok": False,
            "error": str(exc),
            "meeting_title": req.meeting_title,
            "event_id": req.event_id,
            "qa": [],
            "transcript": [],
            "summary": f"Meeting bot failed: {exc}",
            "meet_url": req.meet_url,
            "start": req.start,
            "organizer": req.organizer,
            "attendees": req.attendees,
        }

    payload = {
        "event_id": req.event_id,
        "meeting_title": req.meeting_title,
        "meet_url": req.meet_url,
        "start": req.start,
        "end": req.end,
        "organizer": req.organizer,
        "attendees": req.attendees,
        **result,
    }
    headers = {"Content-Type": "application/json"}
    if WEBHOOK_SECRET:
        headers["X-Webhook-Secret"] = WEBHOOK_SECRET
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            r = await client.post(req.callback_url, json=payload, headers=headers)
            log.info("callback status=%s body=%s", r.status_code, r.text[:200])
    except Exception:
        log.exception("failed to POST callback to %s", req.callback_url)
