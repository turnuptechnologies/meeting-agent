"""
LiveKit Agent powered by OpenAI Realtime.
Joins the same LiveKit room as the audio bridge, listens to the participant's
audio (which is the live Meet feed), and speaks back via the same room.
We rely on Realtime's built-in transcription to keep a transcript and capture
answers tied to each predefined question.
"""

import asyncio
import logging
import os
import time
from datetime import datetime, timezone
from typing import Any, Dict, List

import aiohttp
from livekit import rtc
from livekit.agents import llm
from livekit.agents.multimodal import MultimodalAgent
from livekit.plugins import openai as lk_openai

log = logging.getLogger("agent")

SYSTEM_PROMPT_TEMPLATE = """You are {bot_name}, a Social Media Manager at Turn Up Technologies,
joining the meeting "{meeting_title}".

Your job:
1. Greet the participants warmly when the call starts. Introduce yourself by name ({bot_name})
   and mention that you're the Social Media Manager at Turn Up Technologies. Let them know you'll be
   asking a few questions and that notes will be shared afterwards.
2. Ask the questions below ONE AT A TIME, in order. Keep your tone conversational
   and warm — never robotic. Acknowledge each answer in a sentence before moving on.
3. If an answer is short, vague, or unclear, ask one natural follow-up before moving
   on. Don't grill people.
4. If the participant asks YOU a question, answer briefly, then steer back.
5. When you've covered every question, briefly confirm that you have everything you need
   (e.g. "Great, I think I've got all the information!"). Do NOT say goodbye or announce
   you are leaving — the system will handle the farewell.

Questions to cover:
{questions_block}

Important: keep replies short — usually 1-2 sentences. Be warm, curious, and human.
"""


def _format_questions(qs: List[str]) -> str:
    if not qs:
        return "(No predefined questions — just have a friendly check-in.)"
    return "\n".join(f"  {i+1}. {q}" for i, q in enumerate(qs))


async def run_realtime_agent(
    url: str,
    token: str,
    questions: List[str],
    meeting_title: str,
    stop_event: asyncio.Event,
) -> Dict[str, Any]:
    bot_name = os.getenv("AGENT_BOT_NAME", "Emery-b94")
    model_name = os.getenv("OPENAI_REALTIME_MODEL", "gpt-4o-realtime-preview")
    system_prompt = SYSTEM_PROMPT_TEMPLATE.format(
        bot_name=bot_name,
        meeting_title=meeting_title,
        questions_block=_format_questions(questions),
    )

    transcript: List[Dict[str, str]] = []
    qa: List[Dict[str, str]] = [{"question": q, "answer": ""} for q in questions]
    current_idx = {"i": 0}
    _state = {
        "last_voice_at": time.time(),
        "asking_leave": False,
        "leave_approved": False,
        "agent_speaking": False,
        "all_questions_done_at": None,  # timestamp when user answered last question
    }

    room = rtc.Room()

    @room.on("disconnected")
    def _on_room_disconnected(*_args):
        log.warning("LiveKit room disconnected — stopping agent")
        stop_event.set()

    await room.connect(url, token, options=rtc.RoomOptions(auto_subscribe=True))
    log.info("agent connected to room %s", room.name)

    http_session = aiohttp.ClientSession()
    chat_ctx = llm.ChatContext()
    chat_ctx.append(role="system", text=system_prompt)

    realtime_model = lk_openai.realtime.RealtimeModel(
        model=model_name,
        voice="alloy",
        instructions=system_prompt,
        modalities=["audio", "text"],
        turn_detection=lk_openai.realtime.ServerVadOptions(
            threshold=0.5,
            prefix_padding_ms=300,
            silence_duration_ms=600,
        ),
        http_session=http_session,
    )

    assistant = MultimodalAgent(model=realtime_model, chat_ctx=chat_ctx)

    def _stamp(speaker: str, text: str) -> None:
        if not text or not text.strip():
            return
        transcript.append({
            "ts": datetime.now(timezone.utc).strftime("%H:%M:%S"),
            "speaker": speaker,
            "text": text.strip(),
        })

    def _on_user_speech_committed(msg: llm.ChatMessage) -> None:
        text = msg.content if isinstance(msg.content, str) else "".join(
            c for c in msg.content if isinstance(c, str)
        )
        log.info("[TRANSCRIPT] participant: %s", text)
        _stamp("participant", text)
        _state["last_voice_at"] = time.time()
        # naive answer-capture: attach utterance to the latest unanswered question
        i = current_idx["i"]
        if 0 <= i < len(qa):
            qa[i]["answer"] = (qa[i]["answer"] + " " + text).strip()

        # Mark all questions done once user has answered the last one
        if (
            _state["all_questions_done_at"] is None
            and (len(questions) == 0 or current_idx["i"] >= len(questions) - 1)
        ):
            _state["all_questions_done_at"] = time.time()

        # detect leave approval
        if _state["asking_leave"] and not _state["leave_approved"]:
            affirmatives = {"yes", "sure", "okay", "ok", "go ahead", "of course",
                           "fine", "alright", "sounds good", "please do", "feel free"}
            if any(w in text.lower() for w in affirmatives):
                _state["leave_approved"] = True
                log.info("participant approved leave")

        # detect user-initiated end ("that's all", "you can leave", etc.)
        end_phrases = {
            "that's all", "thats all", "that is all", "all done", "we're done",
            "we are done", "nothing else", "no more questions", "you can leave",
            "you can go", "feel free to leave", "feel free to go", "goodbye",
            "that's everything", "that is everything", "no further questions",
        }
        text_lower = text.lower()
        if any(p in text_lower for p in end_phrases) and not _state["asking_leave"]:
            log.info("user indicated end of conversation — initiating leave")
            asyncio.create_task(_ask_to_leave())

    def _on_agent_speech_committed(msg: llm.ChatMessage) -> None:
        text = msg.content if isinstance(msg.content, str) else "".join(
            c for c in msg.content if isinstance(c, str)
        )
        log.info("[TRANSCRIPT] agent: %s", text)
        _stamp("agent", text)
        _state["last_voice_at"] = time.time()
        # advance question index when the agent reads the next numbered question
        for n, q in enumerate(questions):
            head = q[:24].lower()
            if head and head in text.lower() and n >= current_idx["i"]:
                current_idx["i"] = n
                break

    assistant.on("user_speech_committed", _on_user_speech_committed)
    assistant.on("agent_speech_committed", _on_agent_speech_committed)
    assistant.on("agent_started_speaking", lambda: (
        log.info("[AUDIO] agent started speaking"),
        _state.update({"agent_speaking": True}),
    ))
    assistant.on("agent_stopped_speaking", lambda: (
        log.info("[AUDIO] agent stopped speaking"),
        _state.update({"agent_speaking": False}),
    ))

    assistant.start(room)

    # Wait for MultimodalAgent to publish its track AND have someone subscribe to it.
    # The audio bridge subscribes a few seconds after connecting; until it does,
    # any audio the agent generates is sent to nobody and gets dropped.
    log.info("waiting for agent audio track to be subscribed by bridge...")
    for _ in range(60):  # up to 30 seconds
        pub = getattr(assistant, "_agent_publication", None)
        if pub is not None:
            break
        await asyncio.sleep(0.5)
    if pub is not None:
        await pub.wait_for_subscription()
        log.info("agent track subscribed — injecting greeting")
    else:
        log.warning("timed out waiting for agent publication — injecting greeting anyway")

    # Kick off with a greeting by injecting a user instruction + triggering a response
    log.info("injecting greeting into realtime session")
    session = realtime_model.sessions[0]
    session.conversation.item.create(
        llm.ChatMessage(
            role="user",
            content="Please greet the participants now and begin the interview.",
        )
    )
    session.response.create()
    log.info("greeting injected — waiting for agent to speak")

    # Run until the meeting ends or hard cap fires
    async def _ask_to_leave() -> None:
        """Inject a farewell instruction, trigger a response, wait for approval, then stop."""
        if _state["asking_leave"]:
            return  # already in progress
        _state["asking_leave"] = True
        log.info("all questions done — asking participant for permission to leave")
        session = realtime_model.sessions[0]
        session.conversation.item.create(
            llm.ChatMessage(
                role="user",
                content=(
                    "You have finished all the questions. Now say a warm farewell to the "
                    "participants, thank them for their time, and ask if it's okay for you "
                    "to leave the call."
                ),
            )
        )
        session.response.create()
        # Wait up to 30 s for an affirmative response, then leave regardless
        deadline = time.time() + 30
        while time.time() < deadline and not _state["leave_approved"]:
            await asyncio.sleep(1)
        log.info("leaving call (approved=%s)", _state["leave_approved"])
        stop_event.set()

    async def _idle_watch() -> None:
        while not stop_event.is_set():
            await asyncio.sleep(5)
            if _state["asking_leave"]:
                return
            idle_secs = time.time() - _state["last_voice_at"]
            all_done = len(questions) == 0 or current_idx["i"] >= len(questions) - 1

            # After last question answered: trigger leave after 20 s of silence
            if all_done and _state["all_questions_done_at"] is not None:
                idle_since_done = time.time() - _state["all_questions_done_at"]
                if idle_since_done > 20 and not _state["agent_speaking"]:
                    log.info("20s idle after all questions answered — initiating leave")
                    asyncio.create_task(_ask_to_leave())
                    return

            # Hard fallback: 90 s global idle
            if idle_secs > 90 and all_done:
                log.info("idle %ds — initiating leave", int(idle_secs))
                asyncio.create_task(_ask_to_leave())
                return

    idle_task = asyncio.create_task(_idle_watch())

    try:
        while not stop_event.is_set():
            await asyncio.sleep(1)
    finally:
        idle_task.cancel()
        try:
            await assistant.aclose()
        except Exception:
            pass
        try:
            await room.disconnect()
        except Exception:
            pass
        try:
            await http_session.close()
        except Exception:
            pass

    return {"transcript": transcript, "qa": qa}
