# Transcript — Russian edition

The Russian edition (`out/rvagy-guide.mp4`) is silent: everything spoken is
written on screen. Below is that text, scene by scene, quoted verbatim. The
English edition has its own transcript: `TRANSCRIPT.en.md`.

## 0:00 — what it is

> rvagy · локальный сервер, совместимый с OpenAI
> модели agy / в любом OpenAI-клиенте
> Python 3, только стандартная библиотека. Без аккаунта: запусти с --mock — ответы помечены [mock:...].

Terminal:

```
$ python3 -m openai_proxy.server --mock
openai-proxy 0.1.0 on http://127.0.0.1:8787 (mock)
dashboard: http://127.0.0.1:8787/
```

## 0:06 — two modes, one address

> mock (--mock) отвечает сам и помечает ответы [mock:...].
> antigravity — по умолчанию: идёт в твой аккаунт agy, токен из keyring.

```
$ curl -fsS http://127.0.0.1:8787/healthz
{"status": "ok", "mode": "mock", "version": "0.1.0"}
```

> поле mode в ответе говорит, кто ответил.

## 0:14 — model catalog

> GET /v1/models — тот же формат ответа, что у OpenAI.

```
$ curl -fsS http://127.0.0.1:8787/v1/models | python3 -m json.tool
```

The real response follows: `claude-opus-5-5`, `claude-sonnet-5-5`,
`gemini-4-neon`, `gemini-4-hydrogen` — the IDs Antigravity serves, with the
fake rate limits of mock mode.

## 0:23 — first request

> POST /v1/chat/completions — как у OpenAI. Мок отвечает сразу.

```
$ curl -fsS http://127.0.0.1:8787/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"claude-opus-5-5","messages":[{"role":"user","content":"Say hello."}]}'
```

`content`, tagged `[mock:claude-opus-5-5]`, and `total_tokens` are highlighted in the
response.

## 0:35 — streaming

> "stream": true и -N у curl: текст приходит кусками, конец — data: [DONE].

The real stream follows: `chat.completion.chunk`, pieces in
`choices[0].delta.content`, and the last line `data: [DONE]`.

## 0:45 — dashboard

> запросы с токенами · кэш и график за 14 дней · квоты аккаунта: 5h и weekly ·
> модели: клик копирует · 127.0.0.1:8787

## 0:54 — one request

> системный промпт · промпт пользователя · ответ модели · токены и задержка
> клик по строке журнала

## 1:01 — connect a client

> Любой клиент OpenAI: меняется только base url.

The code is the one from `docs/clients.md` (file `chat.py`), followed by three
addresses:

> Claude Code — ANTHROPIC_BASE_URL=http://127.0.0.1:8787
> Codex — база провайдера http://127.0.0.1:8787/v1
> Kvist — /provider, провайдер rvagy, ключ local

## 1:10 — real models

> Так сервер работает по умолчанию: нужны agy и secret-tool (libsecret).
> Мост читает OAuth-токен из keyring и говорит с Cloud Code Assist.

```
$ python3 -m openai_proxy.server
```

> каталог: fetchAvailableModels + agy models
> reasoning_effort → суффикс модели -low … -max
> GET /v1/limits — квоты 5h и weekly

## 1:17 — if a request fails

> 401 — ключ в Authorization не тот
> 404 model_not_found — id не из каталога режима
> 404 unknown_url — лишний /v1 или /responses
> 429 — подожди retry-after секунд

## 1:24 — next

> README.md — запуск и дашборд
> docs/clients.md — подключение клиентов
> openai_proxy/README.md — эндпоинты, флаги, лимиты
> LICENSE — GPL-3.0-or-later
> Сервер слушает только 127.0.0.1. Токен agy клиенту не передавай.
