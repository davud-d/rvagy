#!/usr/bin/env python3
"""Renders the rvagy video guide frame by frame as raw RGB24 on stdout.

Two editions share this layout: Russian (default) and English (--lang en).
Terminal text is read verbatim from video/capture/*.txt, real responses of the
mock server; the dashboard frames are the real PNG captures (`-en` ones for the
English edition). The script only lays them out.

    python3 video/render/frames.py --frame 12.5 --out video/out/preview.png
    python3 video/render/frames.py --lang en | ffmpeg -f rawvideo ...
"""
import os
import sys

from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
FONTS = os.path.join(ROOT, "video", "fonts")
CAP = os.path.join(ROOT, "video", "capture")

W, H = 1920, 1080
FPS = 25

BG = (9, 9, 9)
PANEL = (17, 17, 17)
EDGE = (42, 42, 42)
TEXT = (242, 242, 242)
SOFT = (206, 206, 206)
DIM = (148, 148, 148)
FAINT = (104, 104, 104)
ACCENT = (255, 59, 48)

M = 96
CW = W - 2 * M


def arg(name, default=None):
    if name in sys.argv:
        return sys.argv[sys.argv.index(name) + 1]
    return default


LANG = arg("--lang", "ru")
if LANG not in ("ru", "en"):
    raise SystemExit(f"unknown language: {LANG}")

# Every word on screen, per edition. Keys are shared by the scenes below, so
# the two films cannot drift apart in layout, only in language.
STRINGS = {
    "ru": {
        "brand": "· видеогайд",
        "hook_kicker": "rvagy · локальный сервер, совместимый с OpenAI",
        "hook_t1": "модели agy",
        "hook_t2": "в любом OpenAI-клиенте",
        "hook_s1": "Python 3, только стандартная библиотека.",
        "hook_s2": "Без аккаунта: запусти с --mock — ответы помечены [mock:...].",
        "modes_title": "два режима на одном адресе",
        "modes_l1": "mock (--mock) отвечает сам и помечает ответы [mock:...].",
        "modes_l2": "antigravity — по умолчанию: идёт в твой аккаунт agy, токен из keyring.",
        "modes_note": "поле mode в ответе говорит, кто ответил.",
        "catalog_title": "каталог моделей",
        "catalog_sub": "GET /v1/models — тот же формат ответа, что у OpenAI.",
        "first_title": "первый запрос",
        "first_sub": "POST /v1/chat/completions — как у OpenAI. Мок отвечает сразу.",
        "stream_title": "стриминг",
        "stream_sub": "\"stream\": true и -N у curl: текст приходит кусками, конец — data: [DONE].",
        "dash_title": "дашборд",
        "dash_lines": ["запросы с токенами", "кэш и график за 14 дней",
                       "квоты аккаунта: 5h и weekly", "модели: клик копирует"],
        "request_title": "один запрос",
        "request_lines": ["системный промпт", "промпт пользователя",
                          "ответ модели", "токены и задержка"],
        "request_foot": "клик по строке журнала",
        "request_url": "127.0.0.1:8787 · запрос",
        "clients_title": "подключить клиента",
        "clients_sub": "Любой клиент OpenAI: меняется только base url.",
        "clients_rows": [
            ("Claude Code", "ANTHROPIC_BASE_URL=http://127.0.0.1:8787"),
            ("Codex", "база провайдера http://127.0.0.1:8787/v1"),
            ("Kvist", "/provider, провайдер rvagy, ключ local"),
        ],
        "live_title": "настоящие модели",
        "live_l1": "Так сервер работает по умолчанию: нужны agy и secret-tool (libsecret).",
        "live_l2": "Мост читает OAuth-токен из keyring и говорит с Cloud Code Assist.",
        "live_notes": ["каталог: fetchAvailableModels + agy models",
                       "reasoning_effort → суффикс модели -low … -max",
                       "GET /v1/limits — квоты 5h и weekly"],
        "errors_title": "если запрос не прошёл",
        "error_rows": [
            ("401", "ключ в Authorization не тот"),
            ("404 model_not_found", "id не из каталога режима"),
            ("404 unknown_url", "лишний /v1 или /responses"),
            ("429", "подожди retry-after секунд"),
        ],
        "end_title": "дальше",
        "end_rows": [
            ("README.md", "запуск и дашборд"),
            ("docs/clients.md", "подключение клиентов"),
            ("openai_proxy/README.md", "эндпоинты, флаги, лимиты"),
            ("LICENSE", "GPL-3.0-or-later"),
        ],
        "end_notes": ["Сервер слушает только 127.0.0.1.",
                      "Токен agy клиенту не передавай."],
        "shot_main": "dashboard.png",
        "shot_request": "dashboard-request.png",
    },
    "en": {
        "brand": "· video guide",
        "hook_kicker": "rvagy · a local server that speaks OpenAI",
        "hook_t1": "agy models",
        "hook_t2": "in any OpenAI client",
        "hook_s1": "Python 3, standard library only.",
        "hook_s2": "No account: run with --mock, replies are tagged [mock:...].",
        "modes_title": "two modes, one address",
        "modes_l1": "mock (--mock) answers by itself and tags every reply [mock:...].",
        "modes_l2": "antigravity is the default: it goes to your agy account, token from the keyring.",
        "modes_note": "the mode field in the reply says who answered.",
        "catalog_title": "model catalog",
        "catalog_sub": "GET /v1/models — the same response shape as OpenAI.",
        "first_title": "first request",
        "first_sub": "POST /v1/chat/completions — like OpenAI. The mock answers at once.",
        "stream_title": "streaming",
        "stream_sub": "\"stream\": true and -N for curl: text arrives in pieces, the end is data: [DONE].",
        "dash_title": "dashboard",
        "dash_lines": ["requests with tokens", "cache reuse and a 14-day chart",
                       "quota: 5h and weekly windows", "models: a click copies the id"],
        "request_title": "one request",
        "request_lines": ["system prompt", "user prompt",
                          "the model's answer", "tokens and latency"],
        "request_foot": "a click on a journal row",
        "request_url": "127.0.0.1:8787 · request",
        "clients_title": "connect a client",
        "clients_sub": "Any OpenAI client: only the base url changes.",
        "clients_rows": [
            ("Claude Code", "ANTHROPIC_BASE_URL=http://127.0.0.1:8787"),
            ("Codex", "provider base http://127.0.0.1:8787/v1"),
            ("Kvist", "/provider, provider rvagy, key local"),
        ],
        "live_title": "real models",
        "live_l1": "This is the default mode: it needs agy and secret-tool (libsecret).",
        "live_l2": "The bridge reads the OAuth token from the keyring and talks to Cloud Code Assist.",
        "live_notes": ["catalog: fetchAvailableModels + agy models",
                       "reasoning_effort → the model id suffix -low … -max",
                       "GET /v1/limits — the 5h and weekly windows"],
        "errors_title": "if a request fails",
        "error_rows": [
            ("401", "the Authorization key is wrong"),
            ("404 model_not_found", "the id is not from this mode's catalog"),
            ("404 unknown_url", "an extra /v1 or /responses"),
            ("429", "wait retry-after seconds"),
        ],
        "end_title": "next",
        "end_rows": [
            ("README.md", "startup and the dashboard"),
            ("docs/clients.md", "connecting clients"),
            ("openai_proxy/README.md", "endpoints, flags, limits"),
            ("LICENSE", "GPL-3.0-or-later"),
        ],
        "end_notes": ["The server listens on 127.0.0.1 only.",
                      "Never hand your agy token to a client."],
        "shot_main": "dashboard-en.png",
        "shot_request": "dashboard-request-en.png",
    },
}

T = STRINGS[LANG]

_fonts = {}


def inter(size, weight=400):
    key = ("i", size, weight)
    if key not in _fonts:
        f = ImageFont.truetype(os.path.join(FONTS, "Inter-Variable.ttf"), size)
        f.set_variation_by_axes([min(32, max(14, size)), weight])
        _fonts[key] = f
    return _fonts[key]


def mono(size, weight="Regular"):
    key = ("m", size, weight)
    if key not in _fonts:
        f = ImageFont.truetype(os.path.join(FONTS, f"JetBrainsMono-{weight}.ttf"), size)
        _fonts[key] = f
    return _fonts[key]


MONO = mono(28)
MONO_MED = mono(28, "Medium")
LINE_H = 40


def read_lines(name):
    with open(os.path.join(CAP, name), encoding="utf-8") as fh:
        return fh.read().replace("\r\n", "\n").rstrip("\n").split("\n")


def wrap(text, font, width):
    if not text:
        return [""]
    out, line = [], ""
    for ch in text:
        probe = line + ch
        if font.getlength(probe) > width and line:
            out.append(line)
            line = ch
        else:
            line = probe
    out.append(line)
    return out


def wrap_words(text, font, width):
    words, out, line = text.split(" "), [], ""
    for w in words:
        probe = (line + " " + w).strip()
        if font.getlength(probe) > width and line:
            out.append(line)
            line = w
        else:
            line = probe
    out.append(line)
    return out


# ---------------------------------------------------------------- terminal

def panel(d, box, title=None):
    x, y, w, h = box
    d.rounded_rectangle([x, y, x + w, y + h], radius=14, fill=PANEL, outline=EDGE, width=1)
    if title:
        d.text((x + 32, y + 31), title, font=mono(22), fill=FAINT, anchor="lm")
        d.line([x + 1, y + 62, x + w - 1, y + 62], fill=EDGE)
    return y + 62


def build_plan(rows, width, cps=110, stagger=0.11, start=0.6):
    plan, t = [], start
    for kind, text in rows:
        if kind == "blank":
            plan.append(["blank", "", t, 0.0])
            t += 0.06
            continue
        chunks = wrap(text, MONO, width)
        for j, chunk in enumerate(chunks):
            k = kind
            if j > 0 and kind == "cmd":
                k = "cont"
            if k in ("cmd", "cont"):
                dur = len(chunk) / cps
                plan.append([k, chunk, t, dur])
                t += dur + 0.10
            else:
                plan.append([k, chunk, t, 0.0])
                t += stagger
    return plan


COLORS = {
    "cmd": TEXT,
    "cont": TEXT,
    "out": SOFT,
    "hl": (255, 255, 255),
    "dim": DIM,
    "err": ACCENT,
    "blank": BG,
}


def draw_terminal(d, box, plan, t):
    x, y, w, h = box
    top = y + 62 + 20
    rows_max = int((h - 62 - 32) // LINE_H)

    shown = []
    for kind, text, start, dur in plan:
        if t < start:
            break
        if dur > 0 and t < start + dur:
            n = max(0, int((t - start) / dur * len(text)))
            shown.append((kind, text[:n], True))
        else:
            shown.append((kind, text, False))
    if not shown:
        return
    offset = max(0, len(shown) - rows_max)
    window = shown[offset:offset + rows_max]

    for row, (kind, text, partial) in enumerate(window):
        yy = top + row * LINE_H
        if kind == "blank":
            continue
        cx = x + 36
        if kind == "cmd":
            d.text((cx, yy), "$", font=MONO, fill=FAINT)
            cx += 24
        color = COLORS.get(kind, SOFT)
        d.text((cx, yy), text, font=MONO if kind != "hl" else MONO_MED, fill=color)
        if partial:
            wid = MONO.getlength(text)
            d.rectangle([cx + wid + 2, yy + 2, cx + wid + 14, yy + 30], fill=TEXT)


# ---------------------------------------------------------------- chrome

def chrome(d, idx, total, t_global, total_dur):
    d.text((M, 56), "rvagy", font=mono(24, "Bold"), fill=TEXT, anchor="lm")
    d.text((M + 78, 56), T["brand"], font=mono(22), fill=FAINT, anchor="lm")
    d.text((W - M, 56), f"{idx:02d} / {total:02d}", font=mono(22), fill=FAINT, anchor="rm")
    d.rectangle([0, H - 8, W, H - 6], fill=(32, 32, 32))
    d.rectangle([0, H - 8, int(W * min(1.0, t_global / total_dur)), H - 6], fill=(170, 170, 170))


def mix(fg, a, bg=BG):
    return tuple(int(bg[i] + (fg[i] - bg[i]) * a) for i in range(3))


def a_of(t, delay, dur=0.16):
    return max(0.0, min(1.0, (t - delay) / dur))


# ---------------------------------------------------------------- assets

START = read_lines("00-server-start.txt")[:2]
HEALTH = read_lines("01-healthz.txt")
MODELS = read_lines("02-models.txt")
CHAT = read_lines("03-chat.txt")
STREAM = read_lines("04-stream.txt")

DASH = Image.open(os.path.join(CAP, T["shot_main"])).convert("RGB")
DASH_REQ = Image.open(os.path.join(CAP, T["shot_request"])).convert("RGB")

_scaled = {}


def scaled(image, nw, nh):
    """Resize a screenshot once; every frame pastes the same pixels."""
    key = (id(image), nw, nh)
    if key not in _scaled:
        _scaled[key] = image.resize((nw, nh), Image.LANCZOS)
    return _scaled[key]


# ---------------------------------------------------------------- scenes

SCENES = []


def scene(dur):
    def deco(fn):
        SCENES.append((dur, fn))
        return fn
    return deco


@scene(6)
def s_hook(d, img, t):
    d.text((M, 150), T["hook_kicker"], font=mono(24), fill=DIM)
    d.text((M, 200), T["hook_t1"], font=inter(88, 600), fill=TEXT)
    d.text((M, 300), T["hook_t2"], font=inter(88, 600), fill=TEXT)
    d.text((M, 440), T["hook_s1"], font=inter(34), fill=DIM)
    d.text((M, 486), T["hook_s2"], font=inter(34), fill=DIM)
    box = (M, 580, CW, 400)
    panel(d, box, "terminal")
    plan = build_plan([
        ("cmd", "python3 -m openai_proxy.server --mock"),
        ("out", START[0]),
        ("out", START[1]),
    ], CW - 72, start=0.25)
    draw_terminal(d, box, plan, t)


@scene(8)
def s_modes(d, img, t):
    d.text((M, 150), T["modes_title"], font=inter(64, 600), fill=TEXT)
    d.text((M, 250), T["modes_l1"], font=inter(34), fill=DIM)
    d.text((M, 296), T["modes_l2"], font=inter(34), fill=DIM)
    box = (M, 380, CW, 330)
    panel(d, box, "curl · 127.0.0.1:8787")
    plan = build_plan([
        ("cmd", "curl -fsS http://127.0.0.1:8787/healthz"),
        ("blank", ""),
        ("hl", HEALTH[0]),
    ], CW - 72, start=0.1)
    draw_terminal(d, box, plan, t)
    if t > 2.2:
        d.text((M, 760), T["modes_note"], font=inter(30), fill=FAINT)


@scene(9)
def s_catalog(d, img, t):
    d.text((M, 140), T["catalog_title"], font=inter(60, 600), fill=TEXT)
    d.text((M, 226), T["catalog_sub"], font=inter(32), fill=DIM)
    box = (M, 300, CW, 700)
    panel(d, box, "curl · 127.0.0.1:8787")
    rows = [("cmd", "curl -fsS http://127.0.0.1:8787/v1/models | python3 -m json.tool")]
    for line in MODELS:
        if '"id"' in line:
            rows.append(("hl", line))
        else:
            rows.append(("out", line))
    plan = build_plan(rows, CW - 72, start=0.1, stagger=0.12)
    draw_terminal(d, box, plan, t)


@scene(12)
def s_first(d, img, t):
    d.text((M, 140), T["first_title"], font=inter(60, 600), fill=TEXT)
    d.text((M, 226), T["first_sub"], font=inter(32), fill=DIM)
    box = (M, 290, CW, 720)
    panel(d, box, "curl · 127.0.0.1:8787")
    rows = [
        ("cmd", "curl -fsS http://127.0.0.1:8787/v1/chat/completions \\"),
        ("cont", "-H 'Content-Type: application/json' \\"),
        ("cont", "-d '{\"model\":\"claude-opus-5-5\",\"messages\":[{\"role\":\"user\",\"content\":\"Say hello.\"}]}'"),
    ]
    for line in CHAT:
        if '"content"' in line or '"total_tokens"' in line:
            rows.append(("hl", line))
        else:
            rows.append(("out", line))
    plan = build_plan(rows, CW - 72, start=0.1, stagger=0.14)
    draw_terminal(d, box, plan, t)


@scene(10)
def s_stream(d, img, t):
    d.text((M, 140), T["stream_title"], font=inter(60, 600), fill=TEXT)
    d.text((M, 226), T["stream_sub"], font=inter(32), fill=DIM)
    box = (M, 290, CW, 720)
    panel(d, box, "curl · 127.0.0.1:8787")
    rows = [
        ("cmd", "curl -fsS -N http://127.0.0.1:8787/v1/chat/completions \\"),
        ("cont", "-H 'Content-Type: application/json' \\"),
        ("cont", "-d '{\"model\":\"claude-opus-5-5\",\"stream\":true,\"messages\":[{\"role\":\"user\",\"content\":\"Say hello.\"}]}'"),
    ]
    for line in STREAM:
        if not line.strip():
            continue
        if "[DONE]" in line:
            rows.append(("hl", line))
        else:
            rows.append(("out", line))
    plan = build_plan(rows, CW - 72, start=0.1, stagger=0.15)
    draw_terminal(d, box, plan, t)


def window(d, img, box, url, image):
    x, y, w, h = box
    d.rounded_rectangle([x, y, x + w, y + h], radius=16, fill=(14, 14, 14), outline=EDGE, width=1)
    d.text((x + 28, y + 24), url, font=mono(22), fill=FAINT, anchor="lm")
    d.line([x + 1, y + 48, x + w - 1, y + 48], fill=EDGE)
    ix, iy, iw, ih = x + 1, y + 49, w - 2, h - 49
    scale = min(iw / image.width, ih / image.height)
    nw, nh = int(image.width * scale), int(image.height * scale)
    ox, oy = ix + (iw - nw) // 2, iy + (ih - nh) // 2
    img.paste(scaled(image, nw, nh), (ox, oy))


@scene(9)
def s_dash(d, img, t):
    d.text((M, 150), T["dash_title"], font=inter(64, 600), fill=mix(TEXT, a_of(t, 0.05, 0.4)))
    for i, line in enumerate(T["dash_lines"]):
        a = a_of(t, 0.30 + i * 0.22)
        if a <= 0:
            continue
        y = 280 + i * 120
        d.rectangle([M, y + 10, M + 2, y + 90], fill=mix((70, 70, 70), a))
        for j, chunk in enumerate(wrap_words(line, inter(30), 300)):
            d.text((M + 24, y + j * 40), chunk, font=inter(30),
                   fill=mix(SOFT if i < 3 else DIM, a))
    a = a_of(t, 1.25)
    if a > 0:
        d.text((M + 24, 760), "127.0.0.1:8787", font=mono(24), fill=mix(FAINT, a))
    window(d, img, (470, 96, 1370, 950), "127.0.0.1:8787", DASH)


@scene(7)
def s_request(d, img, t):
    d.text((M, 150), T["request_title"], font=inter(64, 600), fill=mix(TEXT, a_of(t, 0.05, 0.4)))
    for i, line in enumerate(T["request_lines"]):
        a = a_of(t, 0.30 + i * 0.22)
        if a <= 0:
            continue
        y = 280 + i * 120
        d.rectangle([M, y + 10, M + 2, y + 90], fill=mix((70, 70, 70), a))
        d.text((M + 24, y), line, font=inter(30), fill=mix(SOFT, a))
    a = a_of(t, 1.25)
    if a > 0:
        d.text((M + 24, 760), T["request_foot"], font=mono(24), fill=mix(FAINT, a))
    window(d, img, (470, 96, 1370, 950), T["request_url"], DASH_REQ)


PY_CODE = [
    "import os",
    "from openai import OpenAI",
    "",
    "client = OpenAI(",
    '    base_url="http://127.0.0.1:8787/v1",',
    '    api_key=os.getenv("RVAGY_KEY", "local"),',
    ")",
    "reply = client.chat.completions.create(",
    '    model=os.getenv("RVAGY_MODEL", "claude-opus-5-5"),',
    '    messages=[{"role": "user", "content": "Say hello."}],',
    ")",
    "print(reply.choices[0].message.content)",
]


@scene(9)
def s_clients(d, img, t):
    d.text((M, 120), T["clients_title"], font=inter(56, 600), fill=mix(TEXT, a_of(t, 0.05, 0.4)))
    d.text((M, 196), T["clients_sub"], font=inter(30), fill=mix(DIM, a_of(t, 0.25, 0.4)))
    box = (M, 240, CW, 600)
    panel(d, box, "chat.py")
    y = box[1] + 92
    for i, line in enumerate(PY_CODE):
        a = a_of(t, 0.3 + i * 0.06, 0.14)
        if a <= 0:
            y += LINE_H
            continue
        color = TEXT if "8787" in line else SOFT
        d.text((M + 36, y), line, font=MONO, fill=mix(color, a))
        y += LINE_H
    y = 880
    for i, (name, value) in enumerate(T["clients_rows"]):
        a = a_of(t, 1.2 + i * 0.25)
        if a > 0:
            d.text((M, y), name, font=inter(26, 500), fill=mix(TEXT, a))
            d.text((M + 196, y - 2), value, font=mono(24), fill=mix(DIM, a))
        y += 48


@scene(7.5)
def s_live(d, img, t):
    d.text((M, 150), T["live_title"], font=inter(60, 600), fill=mix(TEXT, a_of(t, 0.05, 0.4)))
    d.text((M, 236), T["live_l1"], font=inter(32), fill=mix(DIM, a_of(t, 0.25, 0.4)))
    d.text((M, 282), T["live_l2"], font=inter(32), fill=mix(DIM, a_of(t, 0.35, 0.4)))
    box = (M, 370, CW, 260)
    panel(d, box, "terminal")
    plan = build_plan([
        ("cmd", "python3 -m openai_proxy.server"),
    ], CW - 72, start=0.3)
    draw_terminal(d, box, plan, t)
    for i, note in enumerate(T["live_notes"]):
        a = a_of(t, 1.6 + i * 0.3)
        if a > 0:
            d.text((M, 700 + i * 58), note, font=inter(28), fill=mix(DIM, a))


@scene(6.5)
def s_errors(d, img, t):
    d.text((M, 150), T["errors_title"], font=inter(60, 600), fill=mix(TEXT, a_of(t, 0.05, 0.4)))
    y = 300
    for i, (code, text) in enumerate(T["error_rows"]):
        a = a_of(t, 0.25 + i * 0.25)
        if a > 0:
            d.rectangle([M, y + 6, M + 2, y + 52], fill=mix((70, 70, 70), a))
            d.text((M + 24, y), code, font=mono(30, "Medium"), fill=mix(TEXT, a))
            d.text((M + 560, y), text, font=inter(30), fill=mix(DIM, a))
        y += 120


@scene(7.5)
def s_end(d, img, t):
    d.text((M, 150), T["end_title"], font=inter(60, 600), fill=mix(TEXT, a_of(t, 0.05, 0.4)))
    y = 290
    for i, (name, what) in enumerate(T["end_rows"]):
        a = a_of(t, 0.25 + i * 0.25)
        if a > 0:
            d.text((M, y), name, font=mono(28), fill=mix(TEXT, a))
            d.text((M + 560, y), what, font=inter(28), fill=mix(DIM, a))
        y += 86
    for i, line in enumerate(T["end_notes"]):
        a = a_of(t, 1.4 + i * 0.3)
        if a > 0:
            d.text((M, 800 + i * 46), line, font=inter(32), fill=mix(SOFT, a))


# ---------------------------------------------------------------- driver

def total_duration():
    return sum(s[0] for s in SCENES)


def render(t_global):
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    idx, acc = 0, 0.0
    for i, (dur, fn) in enumerate(SCENES):
        if t_global < acc + dur or i == len(SCENES) - 1:
            idx = i
            local = t_global - acc
            break
        acc += dur
    dur, fn = SCENES[idx]
    fn(d, img, min(local, dur))

    # crossfade into the next scene over the last 0.18 s
    fade_len = 0.18
    if idx + 1 < len(SCENES) and local > dur - fade_len:
        nxt = Image.new("RGB", (W, H), BG)
        nd = ImageDraw.Draw(nxt)
        SCENES[idx + 1][1](nd, nxt, 0.0)
        alpha = (local - (dur - fade_len)) / fade_len
        img = Image.blend(img, nxt, max(0.0, min(1.0, alpha)))
        d = ImageDraw.Draw(img)

    chrome(d, idx + 1, len(SCENES), t_global, total_duration())
    return img


def main():
    if "--frame" in sys.argv:
        at = float(arg("--frame"))
        img = render(at)
        out = os.path.join(ROOT, "video", "out", "preview.png")
        if "--out" in sys.argv:
            out = os.path.join(ROOT, arg("--out"))
        img.save(out)
        print(out)
        return

    total = int(total_duration() * FPS)
    first = int(arg("--from", "0"))
    count = int(arg("--count", str(total - first)))
    out = sys.stdout.buffer
    for n in range(first, min(total, first + count)):
        out.write(render(n / FPS).tobytes())


if __name__ == "__main__":
    main()
