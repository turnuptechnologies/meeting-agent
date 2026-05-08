# Local Mac setup — temporary, for testing with hosted n8n

Goal: run the agent service on your Mac, expose it via ngrok, point your hosted n8n at it, fire a test dispatch from n8n, and watch a fake transcript flow back into a new Google Doc.

This uses **MOCK_MODE** so you can validate the whole loop without LiveKit, OpenAI Realtime, headless Chromium, or PulseAudio. Once the loop is green, you flip `MOCK_MODE=false` and add the real keys.

## What you'll need installed on the Mac

- Docker Desktop — https://www.docker.com/products/docker-desktop/
- ngrok — `brew install ngrok` (then `ngrok config add-authtoken <token>` once, free account from ngrok.com)

That's it. No Python, no LiveKit account, no OpenAI key required for the smoke test.

## Step 1 — Verify the env file

`/Users/ammarsiddiqui/Desktop/n8n-coworker/meeting-bot/.env` already exists with sane defaults. Open it and confirm:

```
N8N_WEBHOOK_URL=https://n8n.turnuptechnologies.co/webhook/meeting-done
N8N_WEBHOOK_SECRET=meeting-bot-9k4j2x7q
MOCK_MODE=true
```

The `OPENAI_API_KEY` and `LIVEKIT_*` vars can stay as placeholders for now — MOCK_MODE bypasses them.

## Step 2 — Start the agent

In Terminal:

```bash
cd ~/Desktop/n8n-coworker/meeting-bot
chmod +x start-local.sh tunnel-ngrok.sh test-dispatch.sh
./start-local.sh
```

First build takes ~3–5 minutes (it pulls the Playwright base image). When it finishes you should see:

```
Agent is running at http://localhost:8080
```

Verify in another terminal:

```bash
curl http://localhost:8080/health
# {"status":"ok","active_jobs":0}
```

If anything errored, check `docker compose logs -f agent`.

## Step 3 — Open the ngrok tunnel

In a second terminal:

```bash
cd ~/Desktop/n8n-coworker/meeting-bot
./tunnel-ngrok.sh
```

You'll see:

```
Forwarding   https://abc123.ngrok-free.app -> http://localhost:8080
```

**Leave this terminal open.** Copy the `https://abc123.ngrok-free.app` URL — that's your public agent URL.

## Step 4 — Wire it into n8n

In `https://n8n.turnuptechnologies.co/`:

1. Open the **Meeting Interview Bot** workflow.
2. Click the **Dispatch to Agent** node.
3. Set URL to: `https://abc123.ngrok-free.app/dispatch` (your ngrok URL + `/dispatch`).
4. In the `X-Webhook-Secret` header value, replace the expression with the literal string `meeting-bot-9k4j2x7q` (or set the workflow variable `N8N_WEBHOOK_SECRET` to that same value).
5. Click **Save**.

Also confirm:

- **Webhook /done** node — copy its **Production URL** and paste into your `.env` as `N8N_WEBHOOK_URL`. Restart the agent so it picks up the change: `docker compose restart agent`.
- The `Verify secret` IF node uses the same secret as in `.env`.

## Step 5 — Fire an end-to-end test from n8n

You have two options:

### Option A — Trigger via the workflow

Click **Execute Workflow** at the bottom of the canvas. The cron will fire once. If you have a Google Calendar event in the next 2 minutes with a Meet link, it'll dispatch. The agent (in MOCK_MODE) will sleep 2s, then POST a fake transcript to your `/webhook/meeting-done` endpoint. n8n will then create a new Google Doc in your Drive folder.

### Option B — Skip the cron and curl the agent directly

```bash
cd ~/Desktop/n8n-coworker/meeting-bot
./test-dispatch.sh
```

This sends a fake DispatchRequest. The mock callback flows straight to your hosted n8n's webhook, which creates the doc.

## Step 6 — Confirm

- Check `docker compose logs -f agent` — you should see `MOCK_MODE enabled — skipping browser/agent` and a `callback status=200` line.
- Check your target Google Drive folder — a new doc titled `[Interview Notes] Smoke Test — <date>` should appear.

If both happened, the n8n ↔ agent ↔ Google Drive loop works. Now you can flip the system to "real" mode.

## Step 7 — Switch off mock mode (when ready)

Once you have:

- An OpenAI API key with Realtime API access
- A LiveKit Cloud project (free tier)

Edit `.env`:

```
OPENAI_API_KEY=sk-real-key-here
LIVEKIT_URL=wss://your-project.livekit.cloud
LIVEKIT_API_KEY=APIxxxx
LIVEKIT_API_SECRET=secretxxxx
MOCK_MODE=false
```

Restart: `docker compose restart agent`. Now actual meetings will be joined.

## Cleanup

To stop and remove everything:

```bash
cd ~/Desktop/n8n-coworker/meeting-bot
docker compose down
```

The ngrok URL changes every time you restart `tunnel-ngrok.sh` (free tier). For a stable URL get a paid ngrok plan or use `ngrok http --domain=your-reserved.ngrok-free.app 8080`.

## Common issues

**`docker compose build` fails on `playwright` image pull**
Your Docker Desktop may not have credentials for Microsoft Container Registry. Run `docker pull mcr.microsoft.com/playwright/python:v1.47.0-jammy` first; if that fails, restart Docker Desktop.

**Agent comes up but n8n's HTTP node still 404s**
Make sure the URL ends with `/dispatch`, not just the ngrok host. Also confirm the ngrok tunnel terminal is still running.

**n8n returns 401 from the /done webhook**
The `N8N_WEBHOOK_SECRET` in `.env` must match the secret n8n's `Verify secret` IF node compares against. Restart the agent after changing `.env`.

**MacOS Docker is slow / fans spinning**
The Playwright image is ~2 GB. First boot is heavy; steady-state is light. If you don't need browser audio working locally (i.e., you're staying in MOCK_MODE), this is the only painful step.
