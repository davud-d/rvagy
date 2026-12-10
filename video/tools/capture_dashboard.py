#!/usr/bin/env python3
"""Captures the rvagy dashboard from the mock server with a headless browser.

Starts openai_proxy.server, sends a few real requests, drives Chromium over the
DevTools protocol (no Playwright in this sandbox) and saves PNGs into
video/capture/. Nothing here is drawn by hand: the images are the real page.
"""
import base64
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
OUT = os.path.join(ROOT, "video", "capture")
CHROME = "/usr/lib/chromium/chromium"
PORT = 8787
PROFILE = "/tmp/kvist-chrome-profile"
BASE = f"http://127.0.0.1:{PORT}"

# Which language the dashboard shows in the captures. The page keeps the choice
# in a header button, so the script clicks the one the film's edition needs.
LANG = "ru"
if "--lang" in sys.argv:
    LANG = sys.argv[sys.argv.index("--lang") + 1]
if LANG not in ("ru", "en"):
    raise SystemExit(f"unknown language: {LANG}")
LOCALE = {"ru": "ru-RU", "en": "en-US"}[LANG]
SHOTS = {
    "ru": ("dashboard.png", "dashboard-request.png"),
    "en": ("dashboard-en.png", "dashboard-request-en.png"),
}


def wait_http(url, timeout=30.0):
    end = time.time() + timeout
    while time.time() < end:
        try:
            urllib.request.urlopen(url, timeout=1).read()
            return True
        except Exception:
            time.sleep(0.15)
    raise SystemExit(f"timeout waiting for {url}")


def post(path, body):
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        raw = resp.read()
    try:
        return json.loads(raw)
    except ValueError:
        return raw.decode(errors="replace")  # SSE stream


def seed_requests():
    post("/v1/chat/completions", {
        "model": "claude-opus-5-5", "reasoning_effort": "high",
        "messages": [
            {"role": "system", "content": "You are a code reviewer."},
            {"role": "user", "content": "Refactor this loop into a dict comprehension and explain the change."},
        ],
    })
    post("/v1/chat/completions", {
        "model": "gemini-4-neon",
        "messages": [{"role": "user", "content": "What does x-ratelimit-remaining-tokens mean?"}],
    })
    post("/v1/chat/completions", {
        "model": "gemini-4-hydrogen", "reasoning_effort": "low",
        "messages": [{"role": "user", "content": "Write a unit test for a retry decorator with backoff."}],
    })
    post("/v1/chat/completions", {
        "model": "claude-opus-5-5", "stream": True,
        "messages": [{"role": "user", "content": "Summarise the OpenAI streaming response format."}],
    })
    post("/v1/messages", {
        "model": "claude-opus-5-5", "max_tokens": 256,
        "messages": [{"role": "user", "content": "Review this diff for missing null checks."}],
    })
    post("/v1/responses", {
        "model": "claude-opus-5-5", "input": "List three edge cases for SSE reconnection.",
    })


class WS:
    def __init__(self, url):
        rest = url.split("://", 1)[1]
        hostport, path = rest.split("/", 1)
        host, port = hostport.split(":")
        self.sock = socket.create_connection((host, int(port)))
        key = base64.b64encode(os.urandom(16)).decode()
        req = (
            f"GET /{path} HTTP/1.1\r\nHost: {hostport}\r\nUpgrade: websocket\r\n"
            f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            buf += self.sock.recv(4096)
        self.buf = b""
        self.next_id = 0

    def send(self, obj):
        payload = json.dumps(obj).encode()
        mask = os.urandom(4)
        head = b"\x81"
        n = len(payload)
        if n < 126:
            head += bytes([0x80 | n])
        elif n < 65536:
            head += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            head += bytes([0x80 | 127]) + struct.pack(">Q", n)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self.sock.sendall(head + mask + masked)

    def _read(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise EOFError("socket closed")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def recv(self):
        b1, b2 = self._read(2)
        length = b2 & 0x7F
        if length == 126:
            length = struct.unpack(">H", self._read(2))[0]
        elif length == 127:
            length = struct.unpack(">Q", self._read(8))[0]
        data = self._read(length)
        return json.loads(data.decode())

    def call(self, method, **params):
        self.next_id += 1
        ident = self.next_id
        self.send({"id": ident, "method": method, "params": params})
        while True:
            msg = self.recv()
            if msg.get("id") == ident:
                if "error" in msg:
                    raise RuntimeError(msg["error"])
                return msg.get("result", {})


def evaluate(ws, expression):
    res = ws.call("Runtime.evaluate", expression=expression, returnByValue=True,
                  awaitPromise=True)
    return res.get("result", {}).get("value")


def shoot(ws, path):
    data = ws.call("Page.captureScreenshot", format="png", captureBeyondViewport=False)
    with open(path, "wb") as fh:
        fh.write(base64.b64decode(data["data"]))
    print("saved", os.path.relpath(path, ROOT))


def main():
    if os.path.isdir(PROFILE):
        shutil.rmtree(PROFILE, ignore_errors=True)

    server = subprocess.Popen(
        [sys.executable, "-m", "openai_proxy.server", "--mock", "--port", str(PORT),
         "--log-file", "video/capture/demo-requests.jsonl"],
        cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    chrome = None
    try:
        wait_http(BASE + "/healthz")
        seed_requests()

        chrome = subprocess.Popen(
            [CHROME, "--headless=new", "--no-sandbox", "--disable-gpu",
             "--hide-scrollbars", "--disable-dev-shm-usage", f"--lang={LOCALE}",
             "--force-device-scale-factor=1", "--window-size=1600,1180",
             f"--remote-debugging-port=9222", f"--user-data-dir={PROFILE}",
             "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        wait_http("http://127.0.0.1:9222/json/version", timeout=30)

        targets = json.load(urllib.request.urlopen("http://127.0.0.1:9222/json/list"))
        page = next(t for t in targets if t["type"] == "page")
        ws = WS(page["webSocketDebuggerUrl"])
        ws.call("Page.enable")
        ws.call("Runtime.enable")
        ws.call("Emulation.setDeviceMetricsOverride", width=1600, height=1180,
                deviceScaleFactor=1, mobile=False)
        ws.call("Page.navigate", url=BASE + "/")
        time.sleep(3.0)

        # Switch the dashboard to the film's language, then let the live
        # updates settle before the frame is taken.
        switched = evaluate(ws, f"""
            (() => {{
              const b = [...document.querySelectorAll('button')]
                .find(el => (el.textContent || '').trim() === {json.dumps(LANG)});
              if (!b) return 'no-button';
              b.click();
              return 'clicked';
            }})()
        """)
        print("language", LANG, switched)
        time.sleep(1.5)
        shoot(ws, os.path.join(OUT, SHOTS[LANG][0]))

        # Open the request with the longest prompt (the code-review one).
        clicked = evaluate(ws, """
            (() => {
              const rows = [...document.querySelectorAll('button, tr')]
                .filter(el => (el.textContent || '').includes('claude-opus-5-5') &&
                              (el.textContent || '').includes('high'));
              if (!rows.length) return 'none';
              rows[0].click();
              return 'clicked:' + rows.length;
            })()
        """)
        print("modal", clicked)
        time.sleep(1.5)
        shoot(ws, os.path.join(OUT, SHOTS[LANG][1]))

        ws.send({"id": 9999, "method": "Browser.close", "params": {}})
    finally:
        if chrome is not None:
            chrome.terminate()
        server.terminate()
        for proc in (chrome, server):
            if proc is None:
                continue
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    main()
