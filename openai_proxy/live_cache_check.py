"""Живая проверка кэша промпта: два одинаковых запроса подряд.

Поднимает прокси в этом же процессе (режим antigravity) и шлёт один и тот же
большой промпт дважды, печатая usage каждого ответа. Попадание в кэш на
стороне бэкенда видно по `usage.prompt_tokens_details.cached_tokens`: на
первом запросе поля обычно нет, на повторе оно появляется.

Ходит в настоящий API под OAuth-токеном из keyring, то есть тратит токены
аккаунта. Запускать осознанно.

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
    """Стабильный префикс нужного размера: ~4 символа на токен."""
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
        prog="live_cache_check", description="Два одинаковых запроса: есть ли попадание в кэш промпта."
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
    print(f"model: {args.model}, prefix: {len(prefix)} символов (~{args.prefix_tokens} токенов)")

    server = make_server("127.0.0.1", 0, Config(antigravity=True))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    cached: list[int | None] = []
    try:
        for label in ("1 (холодный)", "2 (повтор)"):
            status, body, error = call(base, payload)
            print(f"\n--- запрос {label}: {status}")
            if body is None:
                print("ошибка:", error)
                continue
            usage = body.get("usage") or {}
            print("usage:", json.dumps(usage, ensure_ascii=False))
            value = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
            print("cached_tokens:", value if value is not None else "— (поля нет)")
            cached.append(value)
    finally:
        server.shutdown()
        server.server_close()

    if len(cached) == 2:
        if cached[1]:
            print(f"\nитог: кэш работает — на повторе {cached[1]} токенов из кэша.")
        else:
            print("\nитог: попадания не видно — поля cached_tokens нет или оно 0 на обоих запросах.")
        return 0
    print("\nитог: проверить не удалось, смотри вывод выше.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
