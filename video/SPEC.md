# SPEC — rvagy video guide

## What it is

Two 1920×1080, 25 fps, 1:31 silent films that share one layout:
`out/rvagy-guide.mp4` with Russian on-screen text and `out/rvagy-guide-en.mp4`
with English. Every word that would be spoken is on screen. The goal is that
someone who has never seen the repository understands in one sitting what rvagy
is, starts the mock server, makes a first request and knows where to read next.

Audience: a developer with Python 3 and a terminal, Russian or English. Commands,
paths and JSON fields stay exactly as they are in the project in both editions.

Format: 16:9, watched in a browser or on YouTube; the type is large enough for a
phone.

## Editions

Both films come from one script and one string table (`STRINGS` in
`render/frames.py`): same scene times, same type, same colours. Only the prose
and the two dashboard screenshots differ. The English screenshots
(`capture/dashboard-en.png`, `capture/dashboard-request-en.png`) are the same
mock server with the dashboard's `en` switch on. Commands, JSON and model ids
are identical in both.

| Edition | File | Transcript |
| --- | --- | --- |
| Russian | `out/rvagy-guide.mp4` | `TRANSCRIPT.md` |
| English | `out/rvagy-guide-en.mp4` | `TRANSCRIPT.en.md` |

## Sources (nothing invented)

| On screen | Where it comes from |
| --- | --- |
| `python3 -m openai_proxy.server` output | a real run, `capture/00-server-start.txt` |
| `GET /healthz` | real response, `01-healthz.txt` |
| `GET /v1/models` | real response, `02-models.txt` |
| `POST /v1/chat/completions` | real response, `03-chat.txt` |
| the SSE stream | real response, `04-stream.txt` |
| dashboard and request window | Chromium screenshots of the mock server, `capture/dashboard*.png` (Russian) and `capture/dashboard-en*.png` (English) |
| modes, the default Antigravity bridge, `/v1/limits`, clients, errors | `README.md`, `docs/clients.ru.md`, `openai_proxy/README.md` |

The capture scripts sit next to them: `capture/capture.sh` (server responses),
`capture/serve_demo.sh` (fills the journal), `tools/capture_dashboard.py`
(screenshots over the DevTools protocol). Everything was taken from the mock
server; no account was used.

## Palette

The project is black and white itself, so the film keeps its palette:

- background `#090909`, panel `#111111`, hairline `#2a2a2a`
- text `#f2f2f2`, secondary `#949494`, chrome `#686868`
- accent `#ff3b30`, which the dashboard reserves for a quota ring below 15 %.
  The film never uses it: there was no reason to.

## Type

- Inter (variable, weights 400/500/600) for headings and prose: 30–34 px in
  descriptions, 56–88 px in headings.
- JetBrains Mono 28 px for the terminal, code, paths and JSON fields. Long lines
  wrap the way a real terminal window wraps them.
- The smallest readable text is 26 px; everything meant to be read is 28 px or
  larger.

## Grid

96 px margins, 1728 px of working width. Top line: `rvagy · видеогайд` on the
left in the Russian edition, `rvagy · video guide` in the English one; the scene
number on the right. A 2 px progress bar runs along the bottom.

The terminal is always the same panel with an address in its title bar, so the
eye never has to relearn it. Screenshots sit in a window frame with a URL bar,
not on a bare card.

## Scenes

| Time | Scene | What happens |
| --- | --- | --- |
| 0:00–0:06 | what it is | headline and the real startup output |
| 0:06–0:14 | two modes | `curl /healthz`, `mode: mock` |
| 0:14–0:23 | catalog | `/v1/models` scrolling to `gemini-4-hydrogen` |
| 0:23–0:35 | first request | command typed, JSON scrolling, `content` and `total_tokens` highlighted |
| 0:35–0:45 | streaming | `"stream": true`, SSE chunks, `data: [DONE]` |
| 0:45–0:54 | dashboard | the live screen: tokens, cache, chart, quota, models |
| 0:54–1:01 | one request | prompts and tokens of a single request |
| 1:01–1:10 | clients | `chat.py` from docs, three addresses for Claude Code, Codex, Kvist |
| 1:10–1:17 | real models | the default Antigravity mode and what changes |
| 1:17–1:24 | errors | 401 / 404 / 429 from `docs/clients.ru.md` |
| 1:24–1:31 | next | four files and two safety notes |

## Motion

Only what a terminal does: characters appear as they are typed (about 110 per
second), output lines arrive one by one, output scrolls. Text elsewhere fades in
place, 160 ms, one line after another, 220 ms apart — nothing slides, nothing
floats. Each scene is cut so that the last line lands three to five seconds
before the next cut: no held frames waiting for nothing. Scene changes are cuts
with a 180 ms dissolve.

## Sound

None. There is no voice in this sandbox (the `piper` package here is a mouse GUI,
not a TTS engine, and no voice model is installed), no music that may be used,
and a synthetic voice nobody asked for is not a default. This is stated in the
report.

## BANNED

What must not appear on screen:

- invented server responses, models or quota numbers
- screenshots of the live account, any token value
- emoji, check marks or exclamation marks used as status
- "Introducing", slogans, subscribe calls
- shadows, glow, gradients, particles
- text under 26 px, and text that must be read but stays less than three seconds

## Verification

- `ffprobe`: duration, frame size, codec, pixel format, colour tags.
- One still per scene, read back through a vision model.
- Every terminal line comes from `capture/*.txt` at render time, so a mismatch
  could only come from editing a scene.
- `python3 video/tools/verify.py` checks the Russian film,
  `python3 video/tools/verify.py rvagy-guide-en.mp4` the English one.
