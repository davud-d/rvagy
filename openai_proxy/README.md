# openai_proxy

A local OpenAI-compatible server built solely on the Python standard library.
Lets any client (SDK, coding agent, script) talk to a familiar OpenAI provider:
the same endpoints, `usage`, `x-ratelimit-*` headers, SSE streaming, and
`reasoning_effort`, including bridging a Google AI / Antigravity (`agy`)
subscription only via explicit opt-in. [Google's FAQ](https://antigravity.google/docs/faq/) prohibits this credential use and raw model proxying; Antigravity access may be suspended.

```sh
python3 -m openai_proxy.server --port 8787
```

By default (or with `--mock`) it runs a deterministic mock: the server tracks tokens and rate limits itself and replies with
text tagged `[mock:...]` so test responses cannot be mistaken for real ones.

Default listen address is `127.0.0.1:8787` (`--host`, `--port`). Three modes
are mutually exclusive: `--antigravity` (live bridge), `--mock` (default), and
`--upstream` (explicit provider URL). `OPENAI_UPSTREAM` no longer selects a mode.
Set `OPENAI_PROXY_KEY` or `--api-key` to protect all API routes, including the
dashboard data and forwarded requests. A local key is required for non-loopback
binds and POSTs with an Origin header. Do not expose plain HTTP to untrusted networks.
The local key is never used as the provider key. With local authentication, configure
provider credentials separately if needed. POST bodies require Content-Length
and are limited to 10 MiB; chunked uploads are not supported.

## Endpoints

| Method and path | Description |
| --- | --- |
| `GET /v1/models` | Model list in OpenAI format |
| `GET /v1/models/{id}` | Single model or 404 `model_not_found` |
| `POST /v1/chat/completions` | Chat completion, SSE streaming, usage, rate limits |
| `POST /v1/messages` | Anthropic Messages protocol, including `tool_use` and SSE |
| `POST /v1/messages/count_tokens` | Estimated `input_tokens` for a Messages request |
| `POST /v1/responses` | OpenAI Responses protocol, including `function_call` and SSE |
| `GET /v1/limits` | Account quota: model groups, `5h` and `weekly` windows (Antigravity mode) |
| `GET /mock/limits` | Rate-limit counters (not part of the OpenAI API) |
| `GET /` | Browser dashboard: requests, tokens, quota (ru/en) |
| `GET /dashboard/api/overview` | Dashboard JSON: summary, daily totals, filtered list |
| `GET /dashboard/api/requests/{id}` | One request: prompts, response, usage, error |
| `GET /dashboard/api/limits` | Quota for the dashboard, `available: false` in mock mode |
| `GET /healthz` | Server mode and version |

## Response Headers

Mock chat responses include `x-request-id`, `openai-model`, `openai-organization`,
`openai-version`, `openai-processing-ms`, and a full set of rate-limit headers:

```
x-ratelimit-limit-requests: 500
x-ratelimit-remaining-requests: 499
x-ratelimit-reset-requests: 59.8s
x-ratelimit-limit-tokens: 500000
x-ratelimit-remaining-tokens: 499900
x-ratelimit-reset-tokens: 59.8s
```

When exceeded, the server returns `429` with `retry-after`,
`error.type = rate_limit_error`, and `error.code = rate_limit_exceeded`,
matching OpenAI's format.

## Models, Effort, and Tokens

The mock catalog lives in `MODELS` inside `server.py`: id, context window,
allowed `reasoning_effort` levels, and rpm/tpm limits. The IDs are the ones
Antigravity serves, without the effort suffix the bridge appends, so a client
configured against the mock keeps the same model name in Antigravity mode;
`owned_by` names the model family. Context windows, rate limits and `created`
stamps are placeholders (500 rpm / 500k tpm for `claude-opus-5-5`) and easy to
adjust.

`reasoning_effort` is validated per model against the levels `agy --effort`
accepts (`low | medium | high | xhigh | max`; the bridge appends the level to
the model ID). Usage reports
`completion_tokens_details.reasoning_tokens`, scaling with the requested effort.

Tokens are estimated (~4 characters per token) — there is no tokenizer
dependency, so treat mock counts as approximations.

## Antigravity Mode

```sh
python3 -m openai_proxy.server --antigravity
```

This mode spends account quota. The server reads the OAuth token from the same
system keyring entry used by `agy`
(`service=gemini`, `username=antigravity`), refreshes expired tokens, and
translates requests into the internal Cloud Code Assist API:
`/v1internal:loadCodeAssist`, `:fetchAvailableModels`, `:generateContent`,
`:streamGenerateContent?alt=sse`.

Two details are required for the API to accept all models: a CLI-style
`User-Agent` (`antigravity/cli/<version>`) and `metadata.ideType = ANTIGRAVITY,
pluginType = GEMINI` in `loadCodeAssist` (which resolves the project, e.g.
`aicode-consumers`). A bare `antigravity-client` User-Agent works only for
`claude-*`, while `gemini-4-*` returns `404 Requested entity was not found` —
so the bridge identifies itself as the CLI. The version is read from the
installed `agy` binary (`agy --version`), falling back to
`USER_AGENT_FALLBACK_VERSION`.

Token refresh goes through `agy models` when the direct OAuth endpoint asks for
a `client_secret`: `agy models` refreshes the keyring entry cleanly and the
bridge reloads it from the keyring.

- `/v1/models` uses the provider catalog without adding CLI-only IDs. The cache
  is fresh for 5 minutes and can serve stale entries for at most 5 more minutes
  on server errors, not on authorization failures.
- Model IDs in requests omit the effort suffix (`claude-opus-5-5`,
  `gemini-4-neon`): the thinking level (`-low`, `-medium`, `-high`, `-xhigh`,
  `-max`) is derived from `reasoning_effort` (defaulting to `medium`). If the
  requested level is unavailable for that model, the closest available level is
  chosen; explicit suffixed IDs from the client are kept as-is. Unknown models
  return `404 model_not_found`.
- `/v1/chat/completions` — standard JSON or SSE when `"stream": true`; model
  thoughts are returned in `reasoning_content`, and `usage` is mapped from
  `usageMetadata` (including `thoughtsTokenCount` -> `reasoning_tokens`).
  Prompt cache hits, when reported by the backend, appear in
  `usage.prompt_tokens_details.cached_tokens`; run a live check with
  `python3 -m openai_proxy.live_cache_check` (sends two identical requests back
  to back and consumes tokens under your OAuth token).
- `tools` are translated to native tool calls: `functionDeclarations` in the
  request, `tool_calls` in the response (`finish_reason: "tool_calls"`), and
  `role: "tool"` history into `functionResponse`. `thoughtSignature` is encoded
  inside the call `id` and round-tripped back to the backend. Text remains text
  unless `--text-tools` is enabled. With that unsafe option, if a model emits
  a text-formatted tool call (`<tool_use>`, `<tool_call>`, or a ```` ```json ````
  fenced block), it is converted into native `tool_calls`; unrelated JSON is left
  untouched. `tool_choice` (`none`/`required`/named function) maps to
  `toolConfig.functionCallingConfig`.
- `/v1/limits` — account quota grouped cleanly (`Gemini Models`,
  `Claude and GPT models`), each with `5h` and `weekly` windows ordered shortest
  to longest, showing `remaining_percent`, `used_percent`, and `reset_at`. Data
  comes from `agy usage --json` (same keyring entry as chat): the raw
  `retrieveUserQuota` endpoint returns flat buckets without window metadata,
  while the CLI knows the grouping. Cached for 60 seconds.

```json
{
  "object": "limits",
  "status": "SUCCESS",
  "groups": [
    {
      "name": "Claude and GPT models",
      "models": "Models within this group: Claude Opus 5.5, Claude Sonnet 5.5",
      "windows": [
        {"window": "5h", "name": "Five Hour Limit Remaining", "remaining": 0.881297,
         "remaining_percent": 88.13, "used_percent": 11.87,
         "reset_at": "2026-12-09T23:31:40Z"},
        {"window": "weekly", "name": "Weekly Limit Remaining", "remaining": 0.940649,
         "remaining_percent": 94.06, "used_percent": 5.94,
         "reset_at": "2026-12-16T18:31:40Z"}
      ]
    }
  ]
}
```

A token can also be supplied via a file (`--token-file`) or `$AGY_TOKEN` using
the same JSON format as the keyring. Token values are never printed or logged.

## Claude Code and Codex

Two more wire protocols sit on top of the same Chat Completions core, so an
agent that speaks only its own protocol needs no separate adapter. Point Claude
Code's `ANTHROPIC_BASE_URL` at `http://127.0.0.1:8787` and Codex's provider base
URL at `http://127.0.0.1:8787/v1`.

Both routes translate the request, run it through the active backend, and
translate the answer back, including SSE. `POST /v1/messages` (Anthropic) covers
`system`, `user` and `assistant` roles, `tool_use` / `tool_result` history,
custom tools (`input_schema`) with `tool_choice`, `stop_sequences`,
`max_tokens`, `temperature`, `top_p`, and `thinking` (mapped onto
`reasoning_effort`); `POST /v1/messages/count_tokens` answers with the same
approximate count the server uses for limits. `POST /v1/responses` (OpenAI)
covers `instructions`, `input` as a string or as items (`message`,
`function_call`, `function_call_output`), `function` tools with `tool_choice`,
`max_output_tokens`, `text.format` and `reasoning.effort`, and streams the
`response.*` event sequence.

Both work in `antigravity` and `--mock` mode; in `--upstream` mode `/v1/*` is
forwarded verbatim, so these routes stay unavailable there. With `--api-key`,
Anthropic clients may send the key in `x-api-key` as well as in
`Authorization: Bearer`, and errors come back in the Anthropic envelope.
Server-side Anthropic tools (`web_search`, `computer_*`) and built-in Responses
tools (`web_search`, `file_search`) have no upstream equivalent and are dropped
from the translated request; images and `previous_response_id` are not
translated either.

## Dashboard

`http://127.0.0.1:8787/` serves `dashboard.html`, `dashboard.css` and
`dashboard.js` locally, with no build step or third-party assets. Animations
respect the system's reduced-motion preference. Russian and English labels,
a black, white and gray palette (red only when a quota window is nearly
exhausted), recent requests with a token breakdown, a 14-day token
chart, account quota as rings for the Gemini and Claude groups, and a drawer
with the system prompt, user prompt, response, reasoning, tool calls and error
of one request. Search, model and status filters, a live-update toggle, and
`/` to focus the search field.

By default the journal stores metadata only. `--log-content` enables sensitive
prompt, response, reasoning, error and tool data, including access to old content.
Without it legacy content is hidden, not erased. Prefix estimates use keyed hashes.
Normal records are compacted at startup and on writes after expiry or 5,250 rows,
keeping up to 5,000 rows. Legacy lines over 1 MiB are skipped and retained by
count rather than age. For journaled completions (`request_log.py`), the last 500
records stay in memory and, when a log path is set, each one is appended as
JSONL so daily totals survive a restart (14 days of totals, 30 days retained in
the file, `0600` permissions because records carry prompt text). `--no-log`
keeps it in memory only; upstream proxy mode is not journaled.

Token breakdown per request: `prompt`, `completion`, `total`, `cached` (from
`prompt_tokens_details.cached_tokens` when the backend reports it), `matched`
(prefix shared with the previous request, estimated at ~4 characters per token)
and `new` (`prompt - reused`). A reported cache read is used as `reused`;
otherwise the estimated prefix is, and the UI labels which one it shows.

## Upstream Proxy Mode

```sh
python3 -m openai_proxy.server --upstream https://api.openai.com \
    --upstream-key "$OPENAI_API_KEY"
```

Requests to `/v1/*` are forwarded to the upstream API, responses and errors are
passed through verbatim (including SSE), and upstream `x-ratelimit-*` headers
are recorded and exposed at `/mock/limits`. The key can be omitted as a flag and
supplied via `$OPENAI_API_KEY`.

## Flags

| Flag | Description |
| --- | --- |
| `--host`, `--port` | Listen address, default `127.0.0.1:8787` |
| `--api-key` | Require `Authorization: Bearer <key>` |
| `--upstream` | Base URL of an upstream OpenAI-compatible provider |
| `--upstream-key` | API key for upstream |
| `--rpm-scale`, `--tpm-scale` | Limit multipliers (useful for testing 429) |
| `--chunk-delay` | Delay between SSE chunks in seconds |
| `--mock` | Mock mode: deterministic replies, no live calls |
| `--antigravity` | Explicit live bridge; risk of suspension |
| `--log-content` | Opt into sensitive content in memory and, unless `--no-log`, on disk |
| `--text-tools` | Enable unsafe text-to-tool fallback; examples may become calls |
| `--max-concurrent` | Concurrent live POST limit, including streams (default 4) |
| `--max-rpm` | Live POSTs per rolling minute across clients (default 30); local 429 includes Retry-After. Not a token or monetary cap. |
| `--antigravity-base` | Override Cloud Code Assist base URL |
| `--project` | GCP project ID; resolved via `loadCodeAssist` by default |
| `--token-file` | Read OAuth token JSON from file instead of keyring |
| `--log-file` | Dashboard journal path (default `$XDG_STATE_HOME/openai-proxy/requests.jsonl`) |
| `--no-log` | Keep the journal in memory only |

## Tests

```sh
python3 -m unittest discover -s openai_proxy/tests -v
```

Covered: model listing, response shape and usage, prompt-token growth, effort
validation, 404 on unknown models, malformed JSON, streaming with
`include_usage`, remaining-header decrement and 429, `/mock/limits`, API key
auth; for Antigravity — `fetchAvailableModels` catalog, `v1internal` envelope,
`messages` -> `contents` translation, usage mapping, SSE streaming, 401 retry,
keyring secret parsing and token refresh, `tools` and tool-call history
translation, `tool_choice`, native `tool_calls` in JSON and SSE, text-call
fallback, JSON schema sanitization; for `/v1/limits` — group/window parsing,
`5h` before `weekly` ordering, caching, and upstream errors; plus CLI-style
`User-Agent` formatting and transmission; for the journal and dashboard —
token breakdown and prefix matching, JSONL round trip plus file mode, filters
and search, overview/detail endpoints, streaming records, and the API-key gate
(page open, data behind the key). The Messages and Responses routes are covered
twice: their translation as pure functions (roles, tool history, tool choices,
stop reasons, event order) and end to end — against the mock server with
streaming, and against the bridge with a fake upstream client, so `system`,
`tools` and tool results are checked in the request the bridge actually sends.

## Known Limits

- Historical results before hardening (not a current availability guarantee), 2026-12-10: `/v1/models` returns the merged catalog,
  `claude-opus-5-5-high`, `claude-sonnet-5-5-low`, `gemini-4-neon`, and
  `gemini-4-carbon` respond, and SSE with usage works. `404` on `gemini-4-*`
  was caused by the `User-Agent`: a bare `antigravity-client` worked only for
  `claude-*`, whereas `antigravity/cli/<version>` (`agy --version` = `1.5.25`)
  unlocks `gemini-4-*`. Confirmed by intercepting CLI traffic with a local MITM
  proxy (`HTTPS_PROXY` + custom CA): the CLI envelope is `{model, project,
  requestId, requestType, userAgent, request}`, and none of those fields affected
  the 404 — only `User-Agent` did.
- Quota endpoint verified live on 2026-12-10 via `agy usage --json`: returns
  model groups (`Gemini Models`, `Claude and GPT models`), each with `5h` and
  `weekly` windows containing `remaining_fraction` and `reset_time`.
  `/v1/limits` orders windows `5h` -> `weekly` and computes `used_percent`; raw
  `buckets` from `v1internal:retrieveUserQuota` lack window info, so grouping is
  delegated to the CLI.
- `reasoning_effort` is passed as a model ID suffix (`-low`..`-max`, default
  `medium`) rather than a separate field; values outside that set (`minimal`,
  `false`) map to `medium`.
- Images are not supported on any route. `/v1/messages` and `/v1/responses`
  translate custom `function` tools only; server-side and built-in tools are
  dropped from the request rather than emulated.
- `mock` mode estimates tokens approximately without a tokenizer dependency.
