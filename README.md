# rvagy

rvagy lets OpenAI Chat Completions clients use models from an Antigravity CLI (`agy`) account. The repository also contains [notes on the CLI protocol](antigravity/analysis.md) and [its prompt templates](antigravity/prompts.md).

## Install and run

From the repository root, run the local mock with Python 3 (standard library only):

```sh
python3 -m openai_proxy.server
```

Open `http://127.0.0.1:8787/` for the dashboard. Mock is the default, even with `OPENAI_UPSTREAM` set. For supported live inference, use `--upstream` with an authorized OpenAI-compatible API. Set `OPENAI_PROXY_KEY` for local authentication. Only metadata is journaled unless you opt into `--log-content`.

**Account risk:** the experimental `--antigravity` bridge uses the signed-in `agy` account and its quota (Linux: `agy` and `secret-tool` from libsecret). [Google's FAQ](https://antigravity.google/docs/faq/) prohibits using Antigravity credentials in third-party tools and raw model proxies. Access to Antigravity may be suspended. Local limits do not change these terms.

Connect a client: [English](docs/clients.md) · [Русский](docs/clients.ru.md). For upstream forwarding, flags and quota endpoints, see the [server reference](openai_proxy/README.md).

License: [GNU General Public License version 3 or later](LICENSE) (`GPL-3.0-or-later`).
