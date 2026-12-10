#!/usr/bin/env bash
# Starts the mock server and sends a handful of real requests so the
# dashboard has something to show. Stays in the foreground.
set -u
cd "$(dirname "$0")/../.."
python3 -m openai_proxy.server --mock --log-file video/capture/demo-requests.jsonl &
PID=$!
trap 'kill $PID 2>/dev/null' EXIT
BASE="http://127.0.0.1:8787"
for _ in $(seq 1 100); do
  curl -fsS "$BASE/healthz" >/dev/null 2>&1 && break
  sleep 0.1
done

post() {
  curl -fsS "$BASE$1" -H 'Content-Type: application/json' -d "$2" >/dev/null 2>&1
}

post /v1/chat/completions '{"model":"claude-opus-5-5","reasoning_effort":"high","messages":[{"role":"system","content":"You are a code reviewer."},{"role":"user","content":"Refactor this loop into a dict comprehension and explain the change."}]}'
post /v1/chat/completions '{"model":"gemini-4-neon","messages":[{"role":"user","content":"What does x-ratelimit-remaining-tokens mean?"}]}'
post /v1/chat/completions '{"model":"gemini-4-hydrogen","reasoning_effort":"low","messages":[{"role":"user","content":"Write a unit test for a retry decorator with backoff."}]}'
post /v1/chat/completions '{"model":"claude-opus-5-5","stream":true,"messages":[{"role":"user","content":"Summarise the OpenAI streaming response format."}]}'
post /v1/messages '{"model":"claude-opus-5-5","max_tokens":256,"messages":[{"role":"user","content":"Review this diff for missing null checks."}]}'
post /v1/responses '{"model":"claude-opus-5-5","input":"List three edge cases for SSE reconnection."}'
curl -sS "$BASE/v1/models/unknown-model" -H 'Content-Type: application/json' \
  -d '{"model":"unknown-model","messages":[{"role":"user","content":"hi"}]}' >/dev/null 2>&1
curl -fsS "$BASE/v1/models" >/dev/null 2>&1

wait $PID
