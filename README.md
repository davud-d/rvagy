# rvagy

rvagy lets OpenAI Chat Completions clients use models from an Antigravity CLI (`agy`) account. The repository also contains [notes on the CLI protocol](antigravity/analysis.md) and [its prompt templates](antigravity/prompts.md).

## Install and run

Download or clone the repository and open its root directory. The server runs from source with Python 3 and uses only the standard library. To test a client without an account, start the mock server:

```sh
python3 -m openai_proxy.server
```

It listens on `127.0.0.1:8787`. Open `http://127.0.0.1:8787/` for the dashboard: recent requests, token usage and cache reuse, a daily chart, and account quota (English/Russian). To use real models on Linux, install `agy` and `secret-tool` (from `libsecret` on Arch), sign in with `agy`, then stop the mock server and run:

```sh
python3 -m openai_proxy.server --antigravity
```

Connect a client: [English](docs/clients.md) · [Русский](docs/clients.ru.md). For upstream forwarding, flags and quota endpoints, see the [server reference](openai_proxy/README.md).

License: [GNU General Public License version 3 or later](LICENSE) (`GPL-3.0-or-later`).
