# Connect a client to rvagy

[Русский](clients.ru.md) · [Server options](../openai_proxy/README.md)

## First request with curl

From the repository root, start the mock server with `python3 -m openai_proxy.server --mock`. Leave it running and open a second terminal. The examples below need neither an OpenAI key nor an Antigravity account.

```sh
curl -fsS http://127.0.0.1:8787/healthz
curl -fsS http://127.0.0.1:8787/v1/models
curl -fsS http://127.0.0.1:8787/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"claude-opus-5-5","messages":[{"role":"user","content":"Say hello."}]}'
```

Look for `mode: "mock"` in the health response and `[mock:claude-opus-5-5]` in `choices[0].message.content`. For a stream, add `"stream":true` to the request object and `-N` to curl. Read `choices[0].delta.content` from the `data:` events until `data: [DONE]`.

For a real reply, restart the server without `--mock`: Antigravity mode is the default ([install and run](../README.md#install-and-run)). This uses your `agy` account quota. The mock catalog already uses the IDs Antigravity serves, so the same model works in both modes; `/v1/models` in Antigravity mode lists what your account actually has. The Python, Node and Rust examples also accept that ID in `RVAGY_MODEL`.

Keep the server on loopback. If you set `OPENAI_PROXY_KEY` in the server environment, set `RVAGY_KEY` to the same value in the client terminal. Add `-H "Authorization: Bearer $RVAGY_KEY"` to the curl API requests. This key is for rvagy; do not give clients your `agy` OAuth token.

## Python

Create a virtual environment and install the OpenAI SDK there:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install openai
```

Save as `chat.py` and run `.venv/bin/python chat.py`:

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

`local` satisfies the SDK's key requirement when the server has no key configured. Give the SDK the URL ending in `/v1`; it appends `/chat/completions` itself.

## JavaScript and TypeScript

In a Node.js project, run `npm install openai`. Save the following as `chat.mjs` and run `node chat.mjs`. For TypeScript, save the same code as `chat.mts`, install `npm install -D tsx typescript @types/node`, and run `npx tsx chat.mts`.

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

The [Rust client](examples/chat.rs) posts a JSON request with `reqwest` and reads the reply text with `serde_json`. From the rvagy root, create a Cargo project and use the example as its entry point:

```sh
cargo new rvagy-client
cp docs/examples/chat.rs rvagy-client/src/main.rs
cd rvagy-client
cargo add reqwest@0.12 --features blocking,json
cargo add serde_json@1
cargo run
```

## C and C++

The [libcurl client](examples/chat.c) sends the same request and prints the complete JSON response. Install a compiler and the libcurl development headers. From the rvagy root, choose the build for your language:

```sh
cc -std=c11 docs/examples/chat.c -lcurl -o chat-c
./chat-c
```

```sh
c++ -std=c++17 -x c++ docs/examples/chat.c -lcurl -o chat-cpp
./chat-cpp
```

For Antigravity, `body` already names a model that exists in both catalogs; pick another `id` from the live one and rebuild if you want a different model. If you change the example to take a prompt from user input, encode it with a JSON library; quotes and newlines in a prompt need escaping.

## Coding agents

In Kvist, open `/provider` and add a custom OpenAI-compatible provider named `rvagy`. Set its base URL to `http://127.0.0.1:8787/v1`. If asked for a key, enter `local` for the unprotected mock or the configured proxy key. Open `/models` and choose the fast and smart models from the proxy catalog. Use `/status` to check the selection. A tagged mock reply tests the connection; switch to Antigravity and reselect the models before asking the agent to do real work.

Claude Code's [`ANTHROPIC_BASE_URL` setting](https://code.claude.com/docs/en/llm-gateway-protocol) expects a gateway that accepts `POST /v1/messages`; Codex [removed its Chat Completions transport](https://github.com/openai/codex/commit/d2394a2494651b5adeddc940b6c309fd407ac1e3) and uses `/v1/responses`. rvagy serves both routes in mock and Antigravity mode: set Claude Code's base URL to `http://127.0.0.1:8787` and Codex's provider base URL to `http://127.0.0.1:8787/v1`. Each route translates the request, streamed replies and tool calls into the shared Chat Completions core, so no separate adapter is needed. When the server runs with `--api-key`, Claude Code can send the key as `x-api-key`. In `--upstream` mode `/v1/*` is forwarded verbatim, so these routes need mock or Antigravity mode.

## If the request fails

If `/healthz` is unreachable, check the server terminal and the port. A `401` from the local proxy means the bearer key is missing or wrong. For `404 model_not_found`, use an ID from the current mode's catalog; for `404 unknown_url`, check the route (in particular `/responses` or a doubled `/v1`). A mock `429` includes `retry-after` in seconds. In Antigravity mode, `GET /v1/limits` shows account quota and reset times.
