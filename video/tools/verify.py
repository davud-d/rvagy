#!/usr/bin/env python3
"""Checks one rendered guide: container facts, black or frozen stretches, and a
few scene stills for eyeballing.

    python3 video/tools/verify.py [rvagy-guide.mp4]
"""
import glob
import json
import os
import subprocess
import sys

from PIL import Image, ImageChops, ImageStat

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
FILM = sys.argv[1] if len(sys.argv) > 1 else "rvagy-guide.mp4"
VIDEO = os.path.join(ROOT, "video", "out", FILM)
STEM = os.path.splitext(FILM)[0]
CHECK = os.path.join(ROOT, "video", "out", "check", STEM)
THUMBS = os.path.join(CHECK, "thumbs")


def probe():
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format",
         "-show_streams", VIDEO],
        capture_output=True, text=True, check=True,
    ).stdout
    data = json.loads(out)
    st = data["streams"][0]
    fmt = data["format"]
    print("duration", fmt["duration"], "s | size", int(fmt["size"]) // 1024, "KiB")
    print("codec", st["codec_name"], st["profile"], "|", st["width"], "x", st["height"])
    print("pix_fmt", st["pix_fmt"], "| r_frame_rate", st["r_frame_rate"],
          "| nb_frames", st.get("nb_frames"))
    print("color", st.get("color_space"), st.get("color_primaries"), st.get("color_transfer"))


def thumbs():
    os.makedirs(THUMBS, exist_ok=True)
    for name in glob.glob(os.path.join(THUMBS, "*.png")):
        os.remove(name)
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", VIDEO,
         "-vf", "fps=1,scale=480:-1", os.path.join(THUMBS, "%04d.png")],
        check=True,
    )


def analyse():
    files = sorted(glob.glob(os.path.join(THUMBS, "*.png")))
    means, dark, repeats, prev = [], [], [], None
    for i, path in enumerate(files, start=1):
        im = Image.open(path).convert("L")
        mean = ImageStat.Stat(im).mean[0]
        means.append(mean)
        if mean < 6:
            dark.append(i)
        if prev is not None:
            diff = ImageChops.difference(im, prev)
            if ImageStat.Stat(diff).mean[0] < 0.35:
                repeats.append(i)
        prev = im
    print("frames sampled", len(files))
    print("mean brightness min/avg/max",
          round(min(means), 1), round(sum(means) / len(means), 1), round(max(means), 1))
    print("near-black seconds", dark)
    print("frozen seconds (delta < 0.35)", repeats)


def stills():
    for old in glob.glob(os.path.join(CHECK, "still-*.png")):
        os.remove(old)
    for at in (1.0, 4.5, 10, 18, 29, 40, 49, 58, 65, 74, 81, 88, 90.5):
        out = os.path.join(CHECK, f"still-{int(at * 10):04d}.png")
        subprocess.run(
            ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-ss", str(at),
             "-i", VIDEO, "-frames:v", "1", "-vf", "scale=1280:-1", out],
            check=True,
        )
    print("stills in", os.path.relpath(CHECK, ROOT))


if __name__ == "__main__":
    probe()
    thumbs()
    analyse()
    stills()
