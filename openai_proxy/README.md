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

## Эндпоинты

| метод и путь | что делает |
| --- | --- |
| `GET /v1/models` | список моделей в формате OpenAI |
| `GET /v1/models/{id}` | одна модель или 404 `model_not_found` |
| `POST /v1/chat/completions` | ответ, стриминг, usage, лимиты |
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

## Проверка

```fish
python3 -m unittest openai_proxy.tests.test_server -v
```

Покрыто: список моделей, форма ответа и usage, рост prompt-токенов,
валидация effort, 404 на неизвестную модель, битый JSON, стриминг с
`include_usage`, уменьшение remaining и 429, `/mock/limits`, проверка ключа.

## Ограничения

- Тела запросов к настоящему провайдеру не сверялись: в этом окружении нет
  сети, режим `--upstream` проверен только по коду.
- Это заглушка, а не полноценный API: нет `/v1/responses`, `/v1/embeddings`,
  tool-calls и изображений.
