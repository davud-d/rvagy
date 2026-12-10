# Transcript — English edition

The English edition (`out/rvagy-guide-en.mp4`) is silent: everything spoken is
written on screen. Below is that text, scene by scene, quoted verbatim. The
Russian edition is in `TRANSCRIPT.md`.

## 0:00 — what it is

> rvagy · a local server that speaks OpenAI
> agy models / in any OpenAI client
> Python 3, standard library only. No account: run with --mock, replies are tagged [mock:...].

Terminal:

```
$ python3 -m openai_proxy.server --mock
openai-proxy 0.1.0 on http://127.0.0.1:8787 (mock)
dashboard: http://127.0.0.1:8787/
```

## 0:06 — two modes, one address

> mock (--mock) answers by itself and tags every reply [mock:...].
> antigravity is the default: it goes to your agy account, token from the keyring.

```
$ curl -fsS http://127.0.0.1:8787/healthz
{"status": "ok", "mode": "mock", "version": "0.1.0"}
```

> the mode field in the reply says who answered.

## 0:14 — model catalog

> GET /v1/models — the same response shape as OpenAI.

```
$ curl -fsS http://127.0.0.1:8787/v1/models | python3 -m json.tool
```

The real response follows: `claude-opus-5-5`, `claude-sonnet-5-5`,
`gemini-4-neon`, `gemini-4-hydrogen` — the ids Antigravity serves, with the
placeholder rate limits of mock mode.

## 0:23 — first request

> POST /v1/chat/completions — like OpenAI. The mock answers at once.

```
$ curl -fsS http://127.0.0.1:8787/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"claude-opus-5-5","messages":[{"role":"user","content":"Say hello."}]}'
```

`content`, tagged `[mock:claude-opus-5-5]`, and `total_tokens` are highlighted in
the response.

## 0:35 — streaming

> "stream": true and -N for curl: text arrives in pieces, the end is data: [DONE].

The real stream follows: `chat.completion.chunk`, pieces in
`choices[0].delta.content`, and the last line `data: [DONE]`.

## 0:45 — dashboard

> requests with tokens · cache reuse and a 14-day chart · quota: 5h and weekly windows · models: a click copies the id · 127.0.0.1:8787

The screen behind the text is the dashboard's English layout, captured from the
mock server.

## 0:54 — one request

> system prompt · user prompt · the model's answer · tokens and latency
> a click on a journal row

## 1:01 — connect a client

> Any OpenAI client: only the base url changes.

The code is the one from `docs/clients.md` (file `chat.py`), followed by three
addresses:

> Claude Code — ANTHROPIC_BASE_URL=http://127.0.0.1:8787
> Codex — provider base http://127.0.0.1:8787/v1
> Kvist — /provider, provider rvagy, key local

## 1:10 — real models

> This is the default mode: it needs agy and secret-tool (libsecret).
> The bridge reads the OAuth token from the keyring and talks to Cloud Code Assist.

```
$ python3 -m openai_proxy.server
```

> catalog: fetchAvailableModels + agy models
> reasoning_effort → the model id suffix -low … -max
> GET /v1/limits — the 5h and weekly windows

## 1:17 — if a request fails

> 401 — the Authorization key is wrong
> 404 model_not_found — the id is not from this mode's catalog
> 404 unknown_url — an extra /v1 or /responses
> 429 — wait retry-after seconds

## 1:24 — next

> README.md — startup and the dashboard
> docs/clients.md — connecting clients
> openai_proxy/README.md — endpoints, flags, limits
> LICENSE — GPL-3.0-or-later
> The server listens on 127.0.0.1 only. Never hand your agy token to a client.
