#!/usr/bin/env bash
# Records real mock-server responses used as screens in the guide.
# Everything lands in video/capture/*.txt; nothing is invented.
set -u
OUT="$(dirname "$0")"
PORT=8787
BASE="http://127.0.0.1:${PORT}"

python3 -m openai_proxy.server --mock --port "$PORT" > "$OUT/00-server-start.txt" 2>&1 &
PID=$!
trap 'kill $PID 2>/dev/null' EXIT
for _ in $(seq 1 100); do
  curl -fsS "$BASE/healthz" >/dev/null 2>&1 && break
  sleep 0.1
done

curl -fsS "$BASE/healthz" > "$OUT/01-healthz.txt" 2>&1
curl -fsS "$BASE/v1/models" | python3 -m json.tool > "$OUT/02-models.txt" 2>&1
curl -fsS "$BASE/v1/chat/completions" \
  -H 'Content-Type: application/json' \
  -d '{"model":"claude-opus-5-5","messages":[{"role":"user","content":"Say hello."}]}' \
  | python3 -m json.tool > "$OUT/03-chat.txt" 2>&1
curl -fsS -N "$BASE/v1/chat/completions" \
  -H 'Content-Type: application/json' \
  -d '{"model":"claude-opus-5-5","stream":true,"messages":[{"role":"user","content":"Say hello."}]}' \
  > "$OUT/04-stream.txt" 2>&1
curl -fsS "$BASE/mock/limits" | python3 -m json.tool > "$OUT/05-limits.txt" 2>&1
curl -fsS "$BASE/v1/messages" \
  -H 'Content-Type: application/json' \
  -H 'x-api-key: local' \
  -d '{"model":"claude-opus-5-5","max_tokens":64,"messages":[{"role":"user","content":"Say hello."}]}' \
  | python3 -m json.tool > "$OUT/06-messages.txt" 2>&1
curl -fsS "$BASE/v1/responses" \
  -H 'Content-Type: application/json' \
  -d '{"model":"claude-opus-5-5","input":"Say hello."}' \
  | python3 -m json.tool > "$OUT/07-responses.txt" 2>&1
curl -fsS "$BASE/v1/models/does-not-exist" -o "$OUT/08-404-body.txt" -w '%{http_code}' \
  > "$OUT/08-404-status.txt" 2>&1 || true
curl -fsS "$BASE/v1/models/does-not-exist" > "$OUT/08-404-body.txt" 2>&1 || true
curl -fsS "$BASE/dashboard/api/overview?limit=5" | python3 -m json.tool > "$OUT/09-dashboard-overview.txt" 2>&1
curl -sS -o /dev/null -D "$OUT/10-headers.txt" "$BASE/v1/models" 2>&1
python3 -m openai_proxy.server --help > "$OUT/11-help.txt" 2>&1
echo done
