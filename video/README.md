# video

> Historical recordings: the current server starts in mock mode. The live bridge now requires `--antigravity` and carries [account risk](../README.md#install-and-run). Request content is hidden by default.

Two silent guide films for rvagy, 1:31 each and 1920×1080 at 25 fps:
`out/rvagy-guide.mp4` with Russian on-screen text and `out/rvagy-guide-en.mp4`
with English. They share the layout and the cuts; only the prose and the two
dashboard screenshots differ.

| File | What it is |
| --- | --- |
| `out/rvagy-guide.mp4` | the Russian edition |
| `out/rvagy-guide-en.mp4` | the English edition, same cuts |
| `SPEC.md` | every design decision as a number: palette, type, grid, scenes, editions, banned list |
| `TRANSCRIPT.md` | the Russian edition's text on screen, scene by scene |
| `TRANSCRIPT.en.md` | the same for the English edition |
| `capture/` | raw material: real mock-server responses (`*.txt`), the scripts that took them, and the dashboard screenshots in both languages |
| `render/frames.py` | draws every frame and writes raw RGB to stdout; `--lang ru\|en` picks the edition |
| `tools/capture_dashboard.py` | screenshots the dashboard with headless Chromium over the DevTools protocol; `--lang` picks the dashboard language |
| `tools/verify.py` | ffprobe facts, black/frozen frames, scene stills; takes the film name |
| `fonts/` | Inter (variable) and JetBrains Mono, copied here so the render does not depend on the system font list |

## Rebuilding

The renderer reads the terminal text from `capture/*.txt` and the screenshots
from `capture/*.png`, so refresh those first if the server changed. The
dashboard is captured once per language; each run switches the page and writes
its own files:

```sh
bash video/capture/capture.sh                 # server responses -> capture/*.txt
python3 video/tools/capture_dashboard.py --lang ru   # -> dashboard.png, dashboard-request.png
python3 video/tools/capture_dashboard.py --lang en   # -> dashboard-en.png, dashboard-request-en.png
```

Then render and check each edition:

```sh
python3 video/render/frames.py | ffmpeg -y -f rawvideo -pix_fmt rgb24 -s 1920x1080 -r 25 -i - \
  -vf 'scale=out_color_matrix=bt709:out_range=tv,setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709' \
  -c:v libx264 -preset fast -crf 16 -pix_fmt yuv420p -movflags +faststart video/out/rvagy-guide.mp4

python3 video/render/frames.py --lang en | ffmpeg -y -f rawvideo -pix_fmt rgb24 -s 1920x1080 -r 25 -i - \
  -vf 'scale=out_color_matrix=bt709:out_range=tv,setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709' \
  -c:v libx264 -preset fast -crf 16 -pix_fmt yuv420p -movflags +faststart video/out/rvagy-guide-en.mp4

python3 video/tools/verify.py
python3 video/tools/verify.py rvagy-guide-en.mp4
```

A single frame, while working on a scene:

```sh
python3 video/render/frames.py --frame 62 --lang en --out video/out/preview.png
```

`frames.py` also takes `--from N --count M`: on a machine with a CPU cap a
render can be split into chunks with identical encoder settings and joined
with `ffmpeg -f concat -i list.txt -c copy`.

## Fonts

Inter is licensed under the SIL Open Font License 1.1, JetBrains Mono under the
same licence. Both are copied unchanged from the system packages.

## A note on the material

Everything on screen comes from the mock server (`python3 -m openai_proxy.server --mock`)
or from the repository text. The dashboard screenshots were taken from that mock
server in both of its languages, not from a live account; the live-mode scene
shows only the command and the documented behaviour, because it needs a token.
