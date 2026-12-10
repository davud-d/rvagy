# Подключение клиентов к rvagy

[English](clients.md) · [Параметры сервера](../openai_proxy/README.md)

## Первый запрос через curl

В корне репозитория запусти мок-сервер: `python3 -m openai_proxy.server --mock`. Оставь сервер работать, а запросы отправляй из второго терминала. Для примеров ниже не нужны ни ключ OpenAI, ни учётная запись Antigravity.

```sh
curl -fsS http://127.0.0.1:8787/healthz
curl -fsS http://127.0.0.1:8787/v1/models
curl -fsS http://127.0.0.1:8787/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"claude-opus-5-5","messages":[{"role":"user","content":"Say hello."}]}'
```

В первом ответе поле `mode` должно содержать `mock`, а в последнем текст в `choices[0].message.content` начнётся с `[mock:claude-opus-5-5]`. Для потокового ответа добавь `"stream":true` в объект запроса и флаг `-N` к команде curl. Части текста приходят в `choices[0].delta.content` событий `data:`. Конец потока обозначен строкой `data: [DONE]`.

Чтобы ответила настоящая модель, перезапусти сервер без `--mock` — режим Antigravity теперь по умолчанию ([установка и запуск](../README.md#install-and-run)). Запросы расходуют квоту твоего аккаунта `agy`. Снова запроси `/v1/models`: каталог мок-режима уже назван теми же `id`, что отдаёт Antigravity, поэтому модель менять не придётся — в режиме Antigravity он покажет то, что реально выдано твоему аккаунту. В примерах для Python, Node и Rust модель также можно задать переменной `RVAGY_MODEL`.

Оставь сервер на `127.0.0.1`. Если ты задал `OPENAI_PROXY_KEY` в окружении сервера, задай то же значение в `RVAGY_KEY` в терминале клиента. В запросы curl к API добавь `-H "Authorization: Bearer $RVAGY_KEY"`. Это ключ к локальному прокси. Токен OAuth от `agy` клиенту передавать не нужно.

## Python

Создай виртуальное окружение и установи в него SDK OpenAI:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install openai
```

Сохрани пример в `chat.py` и запусти `.venv/bin/python chat.py`:

```python
import os
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8787/v1",
                api_key=os.getenv("RVAGY_KEY", "local"))
reply = client.chat.completions.create(
    model=os.getenv("RVAGY_MODEL", "claude-opus-5-5"),
    messages=[{"role": "user", "content": "Say hello."}],
)
print(reply.choices[0].message.content)
```

Значение `local` нужно SDK: без ключа он не создаст клиент, даже если сам сервер его не требует. В `base_url` укажи адрес до `/v1` включительно. Путь `/chat/completions` SDK добавит сам.

## JavaScript и TypeScript

В проекте на Node.js выполни `npm install openai`. Для JavaScript сохрани код в `chat.mjs` и запусти `node chat.mjs`. Для TypeScript сохрани тот же код в `chat.mts`, установи `npm install -D tsx typescript @types/node` и запусти `npx tsx chat.mts`.

```javascript
import OpenAI from 'openai';

const client = new OpenAI({
  baseURL: 'http://127.0.0.1:8787/v1',
  apiKey: process.env.RVAGY_KEY || 'local',
});
const reply = await client.chat.completions.create({
  model: process.env.RVAGY_MODEL || 'claude-opus-5-5',
  messages: [{ role: 'user', content: 'Say hello.' }],
});
console.log(reply.choices[0].message.content);
```

## Rust

[Пример на Rust](examples/chat.rs) отправляет POST-запрос через `reqwest` и извлекает текст ответа с помощью `serde_json`. Выполни команды из корня rvagy, чтобы собрать его в отдельном проекте Cargo:

```sh
cargo new rvagy-client
cp docs/examples/chat.rs rvagy-client/src/main.rs
cd rvagy-client
cargo add reqwest@0.12 --features blocking,json
cargo add serde_json@1
cargo run
```

## C и C++

[Пример с libcurl](examples/chat.c) выводит ответ сервера целиком в формате JSON. Для сборки нужны компилятор и заголовочные файлы libcurl. В корне rvagy выбери команду для своего языка.

Для C:

```sh
cc -std=c11 docs/examples/chat.c -lcurl -o chat-c
./chat-c
```

Для C++ тот же исходник компилируется так:

```sh
c++ -std=c++17 -x c++ docs/examples/chat.c -lcurl -o chat-cpp
./chat-cpp
```

Для запроса к Antigravity в строке `body` уже стоит модель, которая есть в обоих каталогах; если нужна другая, возьми `id` из живого каталога и пересобери пример. Если будешь читать вопрос из пользовательского ввода, собери тело запроса через библиотеку JSON: кавычки и переносы строк в вопросе требуют экранирования.

## Агенты для работы с кодом

В Kvist открой `/provider` и добавь свой OpenAI-совместимый провайдер с именем `rvagy`. Базовый адрес: `http://127.0.0.1:8787/v1`. Если Kvist просит ключ, введи `local` для тестового сервера без авторизации или свой ключ от прокси. В `/models` выбери быструю и основную модели из каталога прокси. Проверить выбор можно через `/status`. Ответ с меткой `[mock:claude-opus-5-5]` подтверждает связь, но не работу модели. Для реальной задачи переключи сервер на Antigravity: каталог там покажет то, что реально выдано твоему аккаунту.

Claude Code при настройке через [`ANTHROPIC_BASE_URL`](https://code.claude.com/docs/en/llm-gateway-protocol) отправляет запросы на `/v1/messages`. Codex [больше не поддерживает Chat Completions](https://github.com/openai/codex/commit/d2394a2494651b5adeddc940b6c309fd407ac1e3) и обращается к `/v1/responses`. Оба маршрута rvagy обслуживает в режимах mock и Antigravity: адрес Claude Code — `http://127.0.0.1:8787`, базовый адрес провайдера Codex — `http://127.0.0.1:8787/v1`. Каждый маршрут переводит запрос, потоковые ответы и вызовы инструментов в общее ядро Chat Completions, поэтому отдельный адаптер не нужен. Если сервер запущен с `--api-key`, Claude Code может присылать ключ в заголовке `x-api-key`. В режиме `--upstream` путь `/v1/*` уходит наверх как есть, так что эти маршруты работают только в mock и Antigravity.

## Если запрос не прошёл

Если не открывается `/healthz`, проверь порт и вывод сервера в первом терминале. При `401` от локального прокси проверь ключ в заголовке `Authorization`. Ошибка `404 model_not_found` относится к модели: сверь её `id` с каталогом текущего режима. При `404 unknown_url` проверь путь: клиент мог дописать `/responses` или второй `/v1`. При `429` в тестовом режиме заголовок `retry-after` указывает, сколько секунд подождать. В режиме Antigravity остаток квоты и время сброса можно узнать через `GET /v1/limits`.
