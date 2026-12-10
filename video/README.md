# video

The guide for rvagy: `out/rvagy-guide.mp4` — 3:40, 1920×1080, 25 fps, silent,
Russian on-screen text.

| File | What it is |
| --- | --- |
| `out/rvagy-guide.mp4` | the film |
| `SPEC.md` | every design decision as a number: palette, type, grid, scenes, banned list |
| `TRANSCRIPT.md` | all text on screen, scene by scene |
| `capture/` | raw material: real mock-server responses (`*.txt`), the scripts that took them, and the dashboard screenshots |
| `render/frames.py` | draws every frame and writes raw RGB to stdout |
| `tools/capture_dashboard.py` | screenshots the dashboard with headless Chromium over the DevTools protocol |
| `tools/verify.py` | ffprobe facts, black/frozen frames, scene stills |
| `fonts/` | Inter (variable) and JetBrains Mono, copied here so the render does not depend on the system font list |

## Rebuilding

The renderer reads the terminal text from `capture/*.txt` and the screenshots
from `capture/*.png`, so refresh those first if the server changed:

```sh
bash video/capture/capture.sh          # server responses -> capture/*.txt
python3 video/tools/capture_dashboard.py   # dashboard -> capture/*.png
```

Then render and check:

```sh
python3 video/render/frames.py | ffmpeg -y -f rawvideo -pix_fmt rgb24 -s 1920x1080 -r 25 -i - \
  -vf 'scale=out_color_matrix=bt709:out_range=tv,setparams=colorspace=bt709:color_primaries=bt709:color_trc=bt709' \
  -c:v libx264 -preset medium -crf 16 -pix_fmt yuv420p -movflags +faststart video/out/rvagy-guide.mp4

python3 video/tools/verify.py
```

A single frame, while working on a scene:

```sh
python3 video/render/frames.py --frame 62 --out video/out/preview.png
```

## Fonts

Inter is licensed under the SIL Open Font License 1.1, JetBrains Mono under the
same licence. Both are copied unchanged from the system packages.

## A note on the material

Everything on screen comes from the mock server (`python3 -m openai_proxy.server`)
or from the repository text. The dashboard screenshots were taken from that mock
server, not from a live account; the `--antigravity` scene shows only the command
and the documented behaviour, because it needs a token.
