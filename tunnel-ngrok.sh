#!/usr/bin/env bash
# Expose the local agent (port 8080) to the public internet via ngrok.
# Your hosted n8n at n8n.turnuptechnologies.co will use this URL to call /dispatch.
#
# Prereq: brew install ngrok  (then `ngrok config add-authtoken <token>` once)
# Sign up free at https://ngrok.com — the auth token is on your dashboard.

set -euo pipefail

if ! command -v ngrok >/dev/null 2>&1; then
  echo "ngrok not installed. Install with:"
  echo "  brew install ngrok"
  echo "Then sign up at https://ngrok.com, grab your authtoken, and run:"
  echo "  ngrok config add-authtoken <your-token>"
  exit 1
fi

echo "==> Tunneling https://*.ngrok-free.app -> http://localhost:8080"
echo "    Copy the 'Forwarding' URL into your n8n 'Dispatch to Agent' node:"
echo "      <ngrok-url>/dispatch"
echo
ngrok http 8080
