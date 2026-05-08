#!/usr/bin/env bash
# Boot the agent service locally on macOS for testing with the hosted n8n.
# Usage: ./start-local.sh

set -euo pipefail

cd "$(dirname "$0")"

if ! command -v docker >/dev/null 2>&1; then
  echo "ERROR: Docker is not installed. Install Docker Desktop for Mac first:"
  echo "  https://www.docker.com/products/docker-desktop/"
  exit 1
fi

if ! docker info >/dev/null 2>&1; then
  echo "ERROR: Docker daemon is not running. Open Docker Desktop and try again."
  exit 1
fi

if [[ ! -f .env ]]; then
  echo "ERROR: .env not found. Copy .env.example to .env and fill it in."
  exit 1
fi

echo "==> Building agent image (first run takes ~3-5 min)..."
docker compose build

echo "==> Starting agent service..."
docker compose up -d

echo "==> Waiting for /health..."
for i in {1..30}; do
  if curl -fsS http://localhost:8080/health >/dev/null 2>&1; then
    echo "    OK"
    break
  fi
  sleep 1
done

if ! curl -fsS http://localhost:8080/health >/dev/null 2>&1; then
  echo "ERROR: agent did not come up. Logs below:"
  docker compose logs --tail=80 agent
  exit 1
fi

echo
echo "Agent is running at http://localhost:8080"
echo "Health check:  curl http://localhost:8080/health"
echo
echo "Next: in another terminal run"
echo "  ./tunnel-ngrok.sh"
echo "to expose the agent to your hosted n8n."
echo
echo "Tail logs with:  docker compose logs -f agent"
