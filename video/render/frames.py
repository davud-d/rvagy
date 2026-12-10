#!/usr/bin/env python3
"""Renders the rvagy video guide frame by frame as raw RGB24 on stdout.

All terminal text is read verbatim from video/capture/*.txt (real responses of
the mock server), the dashboard frames are the real PNG captures. The script
only lays them out.

    python3 video/render/frames.py --frame 12.5 --out video/out/preview.png
    python3 video/render/frames.py | ffmpeg -f rawvideo ...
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
MONO_BOLD = mono(28, "Bold")
LINE_H = 40


def read_lines(name):
    with open(os.path.join(CAP, name), encoding="utf-8") as fh:
        return fh.read().replace("\r\n", "\n").rstrip("\n").split("\n")


def wrap(text, font, width, draw=None):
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
    inner_w = w - 72
    top = y + 62 + 20
    rows_max = int((h - 62 - 32) // LINE_H)

    shown = []
    for i, (kind, text, start, dur) in enumerate(plan):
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
    d.text((M + 78, 56), "· видеогайд", font=mono(22), fill=FAINT, anchor="lm")
    d.text((W - M, 56), f"{idx:02d} / {total:02d}", font=mono(22), fill=FAINT, anchor="rm")
    d.rectangle([0, H - 8, W, H - 6], fill=(32, 32, 32))
    d.rectangle([0, H - 8, int(W * min(1.0, t_global / total_dur)), H - 6], fill=(170, 170, 170))


def fade(d, box, color=BG, alpha=0):
    pass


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

DASH = Image.open(os.path.join(CAP, "dashboard.png")).convert("RGB")
DASH_REQ = Image.open(os.path.join(CAP, "dashboard-request.png")).convert("RGB")


# ---------------------------------------------------------------- scenes

SCENES = []


def scene(dur):
    def deco(fn):
        SCENES.append((dur, fn))
        return fn
    return deco


@scene(6)
def s_hook(d, img, t):
    a = min(1.0, max(0.0, t / 0.5))
    d.text((M, 150), "rvagy · локальный сервер, совместимый с OpenAI", font=mono(24), fill=DIM)
    d.text((M, 200), "модели agy", font=inter(88, 600), fill=TEXT)
    d.text((M, 300), "в любом OpenAI-клиенте", font=inter(88, 600), fill=TEXT)
    d.text((M, 440), "Python 3, только стандартная библиотека.", font=inter(34), fill=DIM)
    d.text((M, 486), "Начать можно без аккаунта и без ключа.", font=inter(34), fill=DIM)
    box = (M, 580, CW, 400)
    panel(d, box, "terminal")
    plan = build_plan([
        ("cmd", "python3 -m openai_proxy.server"),
        ("out", START[0]),
        ("out", START[1]),
    ], CW - 72, start=0.25)
    draw_terminal(d, box, plan, t)


@scene(8)
def s_modes(d, img, t):
    d.text((M, 150), "два режима на одном адресе", font=inter(64, 600), fill=TEXT)
    d.text((M, 250), "mock отвечает сам и помечает ответы [mock:...].", font=inter(34), fill=DIM)
    d.text((M, 296), "antigravity идёт в твой аккаунт agy: токен берётся из keyring.", font=inter(34), fill=DIM)
    box = (M, 380, CW, 330)
    panel(d, box, "curl · 127.0.0.1:8787")
    plan = build_plan([
        ("cmd", "curl -fsS http://127.0.0.1:8787/healthz"),
        ("blank", ""),
        ("hl", HEALTH[0]),
    ], CW - 72, start=0.1)
    draw_terminal(d, box, plan, t)
    if t > 2.2:
        d.text((M, 760), "поле mode в ответе говорит, кто ответил.", font=inter(30), fill=FAINT)


@scene(9)
def s_catalog(d, img, t):
    d.text((M, 140), "каталог моделей", font=inter(60, 600), fill=TEXT)
    d.text((M, 226), "GET /v1/models — тот же формат ответа, что у OpenAI.", font=inter(32), fill=DIM)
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
    d.text((M, 140), "первый запрос", font=inter(60, 600), fill=TEXT)
    d.text((M, 226), "POST /v1/chat/completions — как у OpenAI. Мок отвечает сразу.", font=inter(32), fill=DIM)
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
    d.text((M, 140), "стриминг", font=inter(60, 600), fill=TEXT)
    d.text((M, 226), "\"stream\": true и -N у curl: текст приходит кусками, конец — data: [DONE].",
           font=inter(32), fill=DIM)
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
    img.paste(image.resize((nw, nh), Image.LANCZOS), (ox, oy))


@scene(9)
def s_dash(d, img, t):
    ra = a_of(t, 0.05, 0.4)
    d.text((M, 150), "дашборд", font=inter(64, 600), fill=mix(TEXT, ra))
    lines = ["запросы с токенами", "кэш и график за 14 дней", "квоты — только с --antigravity",
             "модели: клик копирует"]
    for i, line in enumerate(lines):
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
    d.text((M, 150), "один запрос", font=inter(64, 600), fill=mix(TEXT, a_of(t, 0.05, 0.4)))
    lines = ["системный промпт", "промпт пользователя", "ответ модели", "токены и задержка"]
    for i, line in enumerate(lines):
        a = a_of(t, 0.30 + i * 0.22)
        if a <= 0:
            continue
        y = 280 + i * 120
        d.rectangle([M, y + 10, M + 2, y + 90], fill=mix((70, 70, 70), a))
        d.text((M + 24, y), line, font=inter(30), fill=mix(SOFT, a))
    a = a_of(t, 1.25)
    if a > 0:
        d.text((M + 24, 760), "клик по строке журнала", font=mono(24), fill=mix(FAINT, a))
    window(d, img, (470, 96, 1370, 950), "127.0.0.1:8787 · запрос", DASH_REQ)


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
    d.text((M, 120), "подключить клиента", font=inter(56, 600), fill=mix(TEXT, a_of(t, 0.05, 0.4)))
    d.text((M, 196), "Любой клиент OpenAI: меняется только base url.", font=inter(30),
           fill=mix(DIM, a_of(t, 0.25, 0.4)))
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
    rows = [
        ("Claude Code", "ANTHROPIC_BASE_URL=http://127.0.0.1:8787"),
        ("Codex", "база провайдера http://127.0.0.1:8787/v1"),
        ("Kvist", "/provider, провайдер rvagy, ключ local"),
    ]
    y = 880
    for i, (name, value) in enumerate(rows):
        a = a_of(t, 1.2 + i * 0.25)
        if a > 0:
            d.text((M, y), name, font=inter(26, 500), fill=mix(TEXT, a))
            d.text((M + 196, y - 2), value, font=mono(24), fill=mix(DIM, a))
        y += 48


@scene(7.5)
def s_live(d, img, t):
    d.text((M, 150), "настоящие модели", font=inter(60, 600), fill=mix(TEXT, a_of(t, 0.05, 0.4)))
    d.text((M, 236), "Нужны agy и secret-tool (libsecret), вход — через agy.", font=inter(32),
           fill=mix(DIM, a_of(t, 0.25, 0.4)))
    d.text((M, 282), "Мост читает OAuth-токен из keyring и говорит с Cloud Code Assist.",
           font=inter(32), fill=mix(DIM, a_of(t, 0.35, 0.4)))
    box = (M, 370, CW, 260)
    panel(d, box, "terminal")
    plan = build_plan([
        ("cmd", "python3 -m openai_proxy.server --antigravity"),
    ], CW - 72, start=0.3)
    draw_terminal(d, box, plan, t)
    notes = [
        "каталог: fetchAvailableModels + agy models",
        "reasoning_effort → суффикс модели -low … -max",
        "GET /v1/limits — квоты 5h и weekly",
    ]
    for i, note in enumerate(notes):
        a = a_of(t, 1.6 + i * 0.3)
        if a > 0:
            d.text((M, 700 + i * 58), note, font=inter(28), fill=mix(DIM, a))


@scene(6.5)
def s_errors(d, img, t):
    d.text((M, 150), "если запрос не прошёл", font=inter(60, 600), fill=mix(TEXT, a_of(t, 0.05, 0.4)))
    rows = [
        ("401", "ключ в Authorization не тот"),
        ("404 model_not_found", "id не из каталога режима"),
        ("404 unknown_url", "лишний /v1 или /responses"),
        ("429", "подожди retry-after секунд"),
    ]
    y = 300
    for i, (code, text) in enumerate(rows):
        a = a_of(t, 0.25 + i * 0.25)
        if a > 0:
            d.rectangle([M, y + 6, M + 2, y + 52], fill=mix((70, 70, 70), a))
            d.text((M + 24, y), code, font=mono(30, "Medium"), fill=mix(TEXT, a))
            d.text((M + 560, y), text, font=inter(30), fill=mix(DIM, a))
        y += 120


@scene(7.5)
def s_end(d, img, t):
    d.text((M, 150), "дальше", font=inter(60, 600), fill=mix(TEXT, a_of(t, 0.05, 0.4)))
    rows = [
        ("README.md", "запуск и дашборд"),
        ("docs/clients.md", "подключение клиентов"),
        ("openai_proxy/README.md", "эндпоинты, флаги, лимиты"),
        ("LICENSE", "GPL-3.0-or-later"),
    ]
    y = 290
    for i, (name, what) in enumerate(rows):
        a = a_of(t, 0.25 + i * 0.25)
        if a > 0:
            d.text((M, y), name, font=mono(28), fill=mix(TEXT, a))
            d.text((M + 560, y), what, font=inter(28), fill=mix(DIM, a))
        y += 86
    for i, line in enumerate(["Сервер слушает только 127.0.0.1.",
                              "Токен agy клиенту не передавай."]):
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
        at = float(sys.argv[sys.argv.index("--frame") + 1])
        img = render(at)
        out = os.path.join(ROOT, "video", "out", "preview.png")
        if "--out" in sys.argv:
            out = os.path.join(ROOT, sys.argv[sys.argv.index("--out") + 1])
        img.save(out)
        print(out)
        return

    total = int(total_duration() * FPS)
    out = sys.stdout.buffer
    for n in range(total):
        out.write(render(n / FPS).tobytes())


if __name__ == "__main__":
    main()
