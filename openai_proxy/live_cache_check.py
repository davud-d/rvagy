"""Live prompt cache check: two identical requests back to back.

Starts the proxy in-process (antigravity mode) and sends the same large
prompt twice, printing the usage object from each response. Backend cache
hits show up in `usage.prompt_tokens_details.cached_tokens`: the field is
usually absent on the first request and appears on the repeat.

Calls the live API using your OAuth token from the keyring, consuming account
tokens. Run intentionally.

    python3 -m openai_proxy.live_cache_check
    python3 -m openai_proxy.live_cache_check --model claude-sonnet-5-5-low --prefix-tokens 20000
"""

from __future__ import annotations

import argparse
import json
import threading
import urllib.error
import urllib.request

from .server import Config, make_server

BASE_TEXT = (
    "Reference block for the prompt cache test. openai_proxy/antigravity.py "
    "translates OpenAI chat requests into v1internal GenerateContentRequest "
    "messages and streams responses back as SSE. Identifiers, paths and "
    "numbers stay verbatim in this paragraph so the prefix is stable.\n"
)


def build_prefix(tokens: int) -> str:
    """Build a stable prefix of roughly `tokens` size (~4 chars per token)."""
    return BASE_TEXT * max(1, tokens * 4 // len(BASE_TEXT))


def call(base: str, payload: dict, timeout: float = 300.0) -> tuple[int | None, dict | None, str]:
    request = urllib.request.Request(
        base + "/v1/chat/completions",
        data=json.dumps(payload).encode(),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.loads(response.read()), ""
    except urllib.error.HTTPError as exc:
        return exc.code, None, exc.read().decode("utf-8", "replace")[:400]
    except OSError as exc:
        return None, None, str(exc)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="live_cache_check",
        description="Send two identical requests back to back to check prompt caching.",
    )
    parser.add_argument("--model", default="claude-opus-5-5-high")
    parser.add_argument("--prefix-tokens", type=int, default=12000)
    parser.add_argument("--max-output-tokens", type=int, default=64)
    args = parser.parse_args(argv)

    prefix = build_prefix(args.prefix_tokens)
    payload = {
        "model": args.model,
        "messages": [{"role": "user", "content": prefix + "\n\nAnswer with one word: ok?"}],
        "max_completion_tokens": args.max_output_tokens,
    }
    print(f"model: {args.model}, prefix: {len(prefix)} chars (~{args.prefix_tokens} tokens)")

    server = make_server("127.0.0.1", 0, Config(antigravity=True))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    cached: list[int | None] = []
    try:
        for label in ("1 (cold)", "2 (repeat)"):
            status, body, error = call(base, payload)
            print(f"\n--- request {label}: {status}")
            if body is None:
                print("error:", error)
                continue
            usage = body.get("usage") or {}
            print("usage:", json.dumps(usage, ensure_ascii=False))
            value = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
            print("cached_tokens:", value if value is not None else "— (field absent)")
            cached.append(value)
    finally:
        server.shutdown()
        server.server_close()

    if len(cached) == 2:
        if cached[1]:
            print(f"\nresult: cache hit — {cached[1]} tokens served from cache on repeat.")
        else:
            print("\nresult: no cache hit visible — cached_tokens is absent or 0 on both requests.")
        return 0
    print("\nresult: check failed, see output above.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
