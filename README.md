# Meeting Interview Bot — n8n + LiveKit + OpenAI Realtime

A fully automated bot that:

1. Watches your **Google Calendar** for upcoming meetings
2. Reads a list of **predefined questions** from a Google Doc
3. **Joins the Google Meet** as a participant (headless Chromium)
4. Uses **OpenAI Realtime API** + **LiveKit Agents** to ask the questions in a friendly, conversational tone, follow up naturally, and capture answers
5. Saves the full transcript into a **new Google Doc** named after the meeting, in a Drive folder you choose

## Architecture

```
┌────────────────────┐      ┌──────────────────────┐      ┌─────────────────────┐
│   Google Calendar  │──┐   │   n8n (orchestrator) │      │  Agent Service      │
│   Google Doc       │──┼──▶│  ───────────────────▶│─────▶│  (FastAPI + LiveKit │
│   Google Drive     │──┘   │  Cron → Calendar     │ HTTP │   Agents + OpenAI   │
└────────────────────┘      │  → Read Doc          │      │   Realtime)         │
                            │  → POST /dispatch    │      │                     │
                            │  ◀── webhook /done ──│      │   ┌──────────────┐  │
                            │  → Create Google Doc │      │   │ Playwright   │  │
                            └──────────────────────┘      │   │ Headless     │  │
                                                          │   │ Chrome joins │  │
                                                          │   │ Google Meet  │  │
                                                          │   └──────┬───────┘  │
                                                          │          │ audio    │
                                                          │   ┌──────▼───────┐  │
                                                          │   │ PulseAudio   │  │
                                                          │   │ virtual sink │  │
                                                          │   │ + source     │  │
                                                          │   └──────┬───────┘  │
                                                          │          │          │
                                                          │   ┌──────▼───────┐  │
                                                          │   │ LiveKit Room │  │
                                                          │   │ + Agent w/   │  │
                                                          │   │ OpenAI       │  │
                                                          │   │ Realtime     │  │
                                                          │   └──────────────┘  │
                                                          └─────────────────────┘
```

The agent service is the hard part — it runs in Docker with PulseAudio so the browser's audio in/out can be wired to a LiveKit room. The OpenAI Realtime model talks to the LiveKit room; the room is bridged into Meet via the browser.

## What's in this kit

```
meeting-bot/
├── README.md                  ← you are here
├── docker-compose.yml         ← runs the agent service
├── .env.example               ← copy to .env and fill in
├── n8n-workflow.json          ← import into n8n
└── livekit-agent/
    ├── Dockerfile             ← Chrome + PulseAudio + Python
    ├── requirements.txt
    ├── server.py              ← FastAPI: /dispatch, /done webhook proxy
    ├── meet_bot.py            ← Playwright joins Google Meet
    ├── audio_bridge.py        ← PulseAudio ↔ LiveKit audio routing
    └── agent.py               ← LiveKit Agent + OpenAI Realtime
```

## Prerequisites

- Docker + Docker Compose on your VPS
- A self-hosted n8n instance reachable from the agent service (or vice versa)
- LiveKit Cloud project (or self-hosted LiveKit) — sign up at https://cloud.livekit.io (free tier is fine)
- OpenAI API key with access to `gpt-4o-realtime-preview`
- Google OAuth credentials in n8n with scopes:
  - `calendar.readonly`
  - `documents` (read for the questions doc, write for the notes doc)
  - `drive.file`

## Step 1 — Get LiveKit credentials

1. Go to https://cloud.livekit.io → create a project
2. From **Settings → Keys**, grab:
   - `LIVEKIT_URL` (e.g. `wss://your-project.livekit.cloud`)
   - `LIVEKIT_API_KEY`
   - `LIVEKIT_API_SECRET`

## Step 2 — Configure environment

```bash
cd meeting-bot
cp .env.example .env
# edit .env and fill in:
#   OPENAI_API_KEY
#   LIVEKIT_URL, LIVEKIT_API_KEY, LIVEKIT_API_SECRET
#   N8N_WEBHOOK_URL  (the /done webhook from your n8n workflow)
#   AGENT_BOT_NAME   (display name shown in Meet, e.g. "Interview Assistant")
```

## Step 3 — Boot the agent service

```bash
docker compose up -d --build
docker compose logs -f agent
```

The agent listens on `http://<vps-ip>:8080`. Confirm it's up:

```bash
curl http://localhost:8080/health
# {"status":"ok"}
```

If your n8n is on the same host, both can talk over the Docker network using the service name `agent:8080`.

## Step 4 — Import the n8n workflow

1. In n8n: **Workflows → Import from File** → select `n8n-workflow.json`
2. Open the imported workflow and configure each highlighted node:
   - **Cron** — defaults to every 1 minute
   - **Get Calendar Events** — pick your Google Calendar credential and your calendar
   - **Read Questions Doc** — paste the **document ID** of the Google Doc that holds your questions (the long string in the doc URL)
   - **Dispatch to Agent** — set URL to `http://agent:8080/dispatch` (or your VPS URL)
   - **Webhook /done** — copy the production URL into your `.env` as `N8N_WEBHOOK_URL`
   - **Create Notes Doc** — pick your Google Docs credential
   - **Move to Folder** — set the **Drive folder ID** for the notes folder
3. Activate the workflow.

## Step 5 — Format your questions doc

The agent pulls plain text from the doc and treats each non-empty line that starts with a digit, dash, or bullet as a question. Example:

```
1. Tell me about your background.
2. What attracted you to this role?
3. Walk me through a recent project you led.
- What's your timeline?
- Any constraints we should know about?
```

The system prompt also tells the agent to ask follow-ups naturally, so don't worry about being too rigid.

## Step 6 — Test it

1. Create a test Google Calendar event 2 minutes in the future, with a Google Meet link, and invite yourself
2. Watch `docker compose logs -f agent` — you should see the bot join
3. After the meeting, check the target Drive folder for a new doc titled like `[Interview Notes] <meeting title> — <date>`

## How the conversation works

The agent's system prompt (in `agent.py`) is:

> You are a friendly interview assistant joining a scheduled meeting on behalf of the host. Greet the participants warmly, briefly explain you'll be asking a few questions, and then work through them one by one. Ask follow-ups when answers are short or unclear. Be conversational, not robotic. When you've covered all questions, thank them and let them know notes will be shared after.

You can edit the prompt freely — it's the single most important knob.

## Cost notes

- OpenAI Realtime: ~$0.06/min input audio, ~$0.24/min output audio (gpt-4o-realtime). A 30-min meeting ≈ $5–9.
- LiveKit Cloud free tier covers ~50 hours of agent usage/month.
- Self-host LiveKit if you want zero per-minute infra cost.

## Troubleshooting

**Bot joins but no audio in either direction**
- Check `pactl list short sinks` inside the agent container — you should see `virtual_mic` and `virtual_speaker`
- Chrome must launch with `--use-fake-ui-for-media-stream` and the right audio device flags (already set in `meet_bot.py`)

**Bot stuck on "Waiting for host to admit"**
- Either the host needs to admit it manually, or use a Google Workspace calendar where the bot's account is on the org and auto-admitted. Easiest workaround: have the host turn off "knocking" for the meeting, or invite the bot's Google account directly so it's pre-admitted.

**Transcript not arriving in n8n**
- Check `N8N_WEBHOOK_URL` in `.env` matches the production webhook URL of your n8n workflow exactly
- The agent posts on call end — if the call dies abnormally it still posts what it has
