#!/usr/bin/env bash
# Smoke-test the local agent's /dispatch endpoint.
# - Verifies /health
# - Sends a fake DispatchRequest with a callback to a temporary listener
# - In MOCK_MODE you'll see a callback POST containing a fake transcript

set -euo pipefail

cd "$(dirname "$0")"
source .env

SECRET="${N8N_WEBHOOK_SECRET:-meeting-bot-9k4j2x7q}"

echo "==> /health"
curl -fsS http://localhost:8080/health | tee /dev/stderr
echo

# If you want to capture the callback locally, start a one-shot listener in
# another terminal first:   nc -l 9000
# Then set CALLBACK_URL=http://host.docker.internal:9000/  before running this.
CALLBACK_URL="${CALLBACK_URL:-${N8N_WEBHOOK_URL}}"

echo "==> /dispatch -> $CALLBACK_URL"
curl -fsS -X POST http://localhost:8080/dispatch \
  -H "Content-Type: application/json" \
  -H "X-Webhook-Secret: $SECRET" \
  -d "{
    \"event_id\": \"smoke-$(date +%s)\",
    \"meeting_title\": \"Smoke Test\",
    \"meet_url\": \"https://meet.google.com/aaa-bbbb-ccc\",
    \"start\": \"$(date -u +%Y-%m-%dT%H:%M:%SZ)\",
    \"organizer\": \"ammar@turnuptechnologies.co\",
    \"attendees\": [\"ammar@turnuptechnologies.co\"],
    \"questions\": [\"What is your business name?\", \"What industry are you in?\"],
    \"callback_url\": \"$CALLBACK_URL\"
  }"
echo
echo
echo "Dispatch accepted. The agent will POST a (mock) transcript to:"
echo "  $CALLBACK_URL"
echo "Tail logs with:  docker compose logs -f agent"
