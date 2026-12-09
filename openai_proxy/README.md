# openai_proxy

Локальный OpenAI-совместимый сервер на чистой стандартной библиотеке Python.
Нужен, чтобы клиент (SDK, агент, скрипт) видел привычного провайдера: те же
эндпоинты, `usage`, заголовки `x-ratelimit-*`, SSE-стриминг, `reasoning_effort`.

```fish
python3 -m openai_proxy.server --port 8787
```

По умолчанию работает режим `mock`: сервер сам считает токены и лимиты и
отвечает детерминированным текстом с пометкой `[mock:...]`, чтобы такие
ответы нельзя было спутать с настоящими.

Адрес по умолчанию — `127.0.0.1:8787` (`--host`, `--port`). Режимов три:
`mock`, `--upstream` (прокси к любому OpenAI-совместимому API) и
`--antigravity` (настоящий Antigravity с токеном из keyring).

## Эндпоинты

| метод и путь | что делает |
| --- | --- |
| `GET /v1/models` | список моделей в формате OpenAI |
| `GET /v1/models/{id}` | одна модель или 404 `model_not_found` |
| `POST /v1/chat/completions` | ответ, стриминг, usage, лимиты |
| `GET /v1/limits` | квота аккаунта: группы моделей, окна 5h и weekly (режим `--antigravity`) |
| `GET /mock/limits` | счётчики лимитов (не часть OpenAI API) |
| `GET /healthz` | режим и версия |

## Заголовки ответа

Каждый ответ несёт `x-request-id`, `openai-model`, `openai-organization`,
`openai-version`, `openai-processing-ms` и полный набор лимитов:

```
x-ratelimit-limit-requests: 500
x-ratelimit-remaining-requests: 499
x-ratelimit-reset-requests: 59.8s
x-ratelimit-limit-tokens: 500000
x-ratelimit-remaining-tokens: 499900
x-ratelimit-reset-tokens: 59.8s
```

При превышении — 429 с `retry-after`, `error.type = rate_limit_error` и
`error.code = rate_limit_exceeded`, как у настоящего провайдера.

## Модели, effort и токены

Каталог задан в `MODELS` внутри `server.py`: id, контекст, допустимые уровни
`reasoning_effort`, лимиты rpm/tpm. Список моделей и лимиты — заглушки
(500 rpm / 500k tpm для `gpt-5`), правятся одной строкой.

`reasoning_effort` проверяется по модели: `minimal | low | medium | high`,
у `o4-mini` — без `minimal`. В usage приходит
`completion_tokens_details.reasoning_tokens`, растущий с уровнем effort.

Токены считаются приблизительно (около 4 символов на токен) — токенизатора
в зависимостях нет, поэтому цифры стоит воспринимать как оценку.

## Режим Antigravity

```fish
python3 -m openai_proxy.server --antigravity
```

Токен берётся из той же записи keyring, которой пользуется `agy`
(`service=gemini`, `username=antigravity`), обновляется по `refresh_token`,
а запросы переводятся во внутренний API Cloud Code Assist:
`/v1internal:loadCodeAssist`, `:fetchAvailableModels`, `:generateContent`,
`:streamGenerateContent?alt=sse`.

Два условия, без которых API не отдаёт модели: `User-Agent` в формате самого
CLI (`antigravity/cli/<версия>`) и `metadata.ideType = ANTIGRAVITY,
plugin_type = GEMINI` в `loadCodeAssist` (оттуда приходит проект
`aicode-consumers`). Голое `antigravity-client` сервер принимает только для
`claude-*`, а на `gemini-4-*` отвечает 404 «Requested entity was not found» —
поэтому мост представляется как CLI. Версия для User-Agent читается у
установленного `agy` (`agy --version`), если его нет — берётся константа
`USER_AGENT_FALLBACK_VERSION`.

Обновление токена идёт не напрямую: Google требует `client_secret`, а подобрать
его к client_id из бинаря не удалось. Поэтому, когда `expiry` истёк, мост
запускает `agy models` — тот штатно обновляет токен в keyring — и перечитывает
запись.

- `/v1/models` — живой каталог из `fetchAvailableModels`, дополненный списком
  самого CLI (`agy models`), с кэшем на 5 минут: по одной записи на модель,
  `display_name` без уровня. Сервер отдаёт только включённые аккаунту модели и
  целые семейства (`gemini-4-neon-*`, `gemini-4-carbon-*`) в него не попадают,
  хотя CLI их предлагает — поэтому списки склеиваются, без выдуманных id.
  Если не удались оба источника, отдаётся ошибка, а не пустой список.
- id модели в запросе пишется без уровня (`claude-opus-5-5`,
  `gemini-4-neon`): уровень мышления (`-low`, `-medium`, `-high`, `-xhigh`,
  `-max`) подставляется из `reasoning_effort`, по умолчанию `medium`. Если
  такого уровня у аккаунта нет, берётся ближайший доступный; id с готовым
  суффиксом принимается как есть. Неизвестная модель — 404 `model_not_found`.
- `/v1/chat/completions` — обычный ответ или SSE при `"stream": true`;
  «мысли» модели уходят в `reasoning_content`, usage собирается из
  `usageMetadata` (включая `thoughtsTokenCount` -> `reasoning_tokens`).
  Попадание в кэш промпта, когда бэкенд о нём сообщает, видно в
  `usage.prompt_tokens_details.cached_tokens`; живая проверка —
  `python3 -m openai_proxy.live_cache_check` (два одинаковых запроса подряд,
  тратит токены под твоим OAuth-токеном).
- `tools` переводятся в нативные вызовы: `functionDeclarations` в запросе,
  `tool_calls` в ответе (`finish_reason: "tool_calls"`), история с
  `role: "tool"` — в `functionResponse`. `thoughtSignature` модели едет
  внутри `id` вызова и возвращается обратно в запросе. Если модель всё же
  написала вызов текстом (`<tool_use>`, `<tool_call>`, ```json-блок), он
  переводится в нативные `tool_calls`; посторонний JSON не трогается.
  `tool_choice` (`none`/`required`/конкретная функция) становится
  `toolConfig.functionCallingConfig`.
- `/v1/limits` — квота аккаунта в понятном порядке: группы моделей
  (`Gemini Models`, `Claude and GPT models`), в каждой окна `5h` и `weekly`
  от короткого к длинному, у каждого — `remaining_percent`, `used_percent`
  и `reset_at`. Данные берутся из `agy usage --json` (та же запись keyring,
  что и у чата): серверный `retrieveUserQuota` отдаёт плоские buckets без
  окон, а группировку знает сам CLI. Ответ кэшируется на 60 секунд.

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

Токен можно подложить файлом (`--token-file`) или переменной `$AGY_TOKEN`,
формат тот же, что в keyring. Значение токена нигде не печатается.

## Режим прокси

```fish
python3 -m openai_proxy.server --upstream https://api.openai.com \
    --upstream-key "$OPENAI_API_KEY"
```

Тогда запросы к `/v1/*` уходят в настоящий API, ответы и ошибки
проксируются как есть (включая SSE), а заголовки `x-ratelimit-*` от upstream
запоминаются и видны в `/mock/limits`. Ключ можно не передавать флагом —
он берётся из `OPENAI_API_KEY`.

## Флаги

| флаг | смысл |
| --- | --- |
| `--host`, `--port` | адрес, по умолчанию `127.0.0.1:8787` |
| `--api-key` | требовать `Authorization: Bearer <key>` |
| `--upstream` | базовый URL настоящего провайдера |
| `--upstream-key` | ключ для upstream |
| `--rpm-scale`, `--tpm-scale` | множители лимитов, удобно для проверки 429 |
| `--chunk-delay` | пауза между SSE-чанками, сек |
| `--antigravity` | режим Antigravity: токен из keyring |
| `--antigravity-base` | другой базовый URL Cloud Code Assist |
| `--project` | GCP-проект; по умолчанию из `loadCodeAssist` |
| `--token-file` | JSON с токеном вместо keyring |

## Проверка

```fish
python3 -m unittest openai_proxy.tests.test_server openai_proxy.tests.test_antigravity -v
```

Покрыто: список моделей, форма ответа и usage, рост prompt-токенов,
валидация effort, 404 на неизвестную модель, битый JSON, стриминг с
`include_usage`, уменьшение remaining и 429, `/mock/limits`, проверка ключа;
для Antigravity — каталог из `fetchAvailableModels`, конверт `v1internal`,
перевод `messages` в `contents`, сборка usage, SSE-поток, повтор при 401,
разбор секрета keyring и обновление токена, перевод `tools` и истории
вызовов, `tool_choice`, нативные `tool_calls` в ответе и SSE, текстовый
фолбэк, санитизация JSON-схемы; для `/v1/limits` — разбор групп и окон,
порядок `5h` перед `weekly`, кэш и ошибка upstream; отдельно — формат
`User-Agent` в стиле CLI и то, что клиент его действительно шлёт.

## Ограничения

- Живой API проверен 2026-12-10: `/v1/models` отдаёт 18 моделей,
  `claude-opus-5-5-high` и `claude-sonnet-5-5-low` отвечают, SSE с usage
  работает. 404 на `gemini-4-*` был из-за User-Agent: с голым
  `antigravity-client` сервер принимает только `claude-*`, а с
  `antigravity/cli/<версия>` (`agy --version` = `1.5.25`) отвечает и
  `gemini-4-neon-high`. Запрос cli перехвачен локальным MITM-прокси
  (подмена `HTTPS_PROXY` и своего CA): конверт у него `{model, project,
  requestId, requestType, userAgent, request}`, и ни одно из этих полей на 404
  не влияет — расходился именно User-Agent.
- Квота проверена живьём 2026-12-10, одним запуском `agy usage --json`
  с разрешения человека: две группы (`Gemini Models`, `Claude and GPT models`),
  в каждой окна `5h` и `weekly` с `remaining_fraction` и `reset_time`.
  `/v1/limits` переставляет окна в порядок `5h` → `weekly` и считает
  `used_percent`; сырые `buckets` из `v1internal:retrieveUserQuota` окон
  не содержат, поэтому группировка берётся у CLI.
- `reasoning_effort` уходит не отдельным полем, а суффиксом id модели
  (`-low`…`-max`, по умолчанию `medium`); значения вне этого набора
  (`minimal`, `false`) считаются `medium`.
- Изображения и `/v1/responses` не поддержаны; из `tools` переводятся только
  `function`, остальные типы получают 400.
- Режим `mock` считает токены приблизительно: токенизатора в зависимостях нет.
