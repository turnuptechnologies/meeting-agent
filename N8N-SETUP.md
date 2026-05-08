# n8n setup walkthrough

Since n8n is already open in your browser, here's the click-by-click sequence.

## 1. Create credentials (if not done)

`Credentials → New → Google Calendar OAuth2 API` — paste your client id/secret, run the OAuth flow, save.
`Credentials → New → Google Docs OAuth2 API` — same Google project, same OAuth, save. (You can re-use the same OAuth client; just request the docs + drive scopes.)

## 2. Set workflow variables

After importing `n8n-workflow.json`:

`Workflow → Settings → Variables` (or top-right cog → Variables) and add three:

- `QUESTIONS_DOC_ID` — the doc ID of your predefined-questions doc (the long string between `/d/` and `/edit` in its URL)
- `NOTES_FOLDER_ID` — the Drive folder ID where new notes docs should be saved
- `N8N_WEBHOOK_SECRET` — same value you put in `.env` for the agent service
- `N8N_WEBHOOK_URL` — copy this from the **Webhook /done** node's "Production URL" after the workflow is saved

(You may need to save the workflow once first to get the webhook URL.)

## 3. Wire up credential references

Open each Google node and pick your saved credential from the dropdown — n8n won't auto-resolve the placeholder ids in the imported JSON. Specifically:

- `Get Calendar Events` → Google Calendar credential
- `Read Questions Doc` → Google Docs credential
- `Create Notes Doc` → Google Docs credential
- `Write doc body` → Google Docs credential

## 4. Point the HTTP node at your agent

Open `Dispatch to Agent` → URL field.

- If n8n and the agent run in the same Docker compose project on the same network, leave `http://agent:8080/dispatch`.
- If they're separate, change to `http://<vps-ip>:8080/dispatch` or whatever public URL you exposed.

## 5. Activate

Toggle **Active** in the top right. The cron will start polling every minute. Drop a test event on your calendar 2–3 minutes out with a Meet link to see it work.

## 6. The two flows in this workflow

**Flow A — Dispatcher (active every minute):**
`Cron → Build window → Get Calendar Events → Filter Meet events → Read Questions Doc → Parse questions → Dispatch to Agent`

**Flow B — Webhook receiver (triggered by the agent when a meeting ends):**
`Webhook /done → Verify secret → Format notes → Create Notes Doc → Write doc body → Respond OK`

If the secret is wrong, it short-circuits to `Respond 401`.
