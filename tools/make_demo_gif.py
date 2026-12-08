"""Render docs/demo.gif: a short terminal animation of one shift.

Run: python tools/make_demo_gif.py
Requires Pillow (dev-only). The GIF is committed so contributors do not need it.
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

W, H = 820, 480
PAD = 22
LINE_H = 20
TOP = 56

BG_OUT = "#010409"
WIN = "#0d1117"
TITLE = "#161b22"
BORDER = "#30363d"
TEXT = "#c9d1d9"
DIM = "#8b949e"
GREEN = "#3fb950"
RED = "#f85149"
CYAN = "#79c0ff"
YELLOW = "#d29922"
PURPLE = "#bc8cff"

FONT_DIR = Path("C:/Windows/Fonts")
BODY = ImageFont.truetype(str(FONT_DIR / "consola.ttf"), 15)
BOLD = ImageFont.truetype(str(FONT_DIR / "consolab.ttf"), 15)
SMALL = ImageFont.truetype(str(FONT_DIR / "consolab.ttf"), 13)

ROOT = Path(__file__).resolve().parents[1]
OUT_GIF = ROOT / "docs" / "demo.gif"
OUT_PNG = ROOT / "docs" / "demo.png"

# A line is a list of (text, colour) segments.
Line = list[tuple[str, str]]

STEPS: list[dict] = [
    {
        "cmd": 'handover init',
        "out": [[("initialised .handover", DIM)]],
    },
    {
        "cmd": 'handover add "run tests" -- python -m pytest -q',
        "out": [[("t-9f2c1a", CYAN)]],
    },
    {
        "cmd": 'handover add "build docs" -- python -m mkdocs build',
        "out": [[("t-4b7e02", CYAN)]],
    },
    {
        "cmd": 'handover add "flaky test" -- python -m pytest tests/test_queue.py',
        "out": [[("t-77d0be", CYAN)]],
    },
    {
        "cmd": "handover run --max-parallel 2",
        "out": [
            [("  [slot 1] claim t-9f2c1a   run tests", DIM)],
            [("  [slot 2] claim t-4b7e02   build docs", DIM)],
            [("  done      t-9f2c1a   1.4s", GREEN)],
            [("  done      t-4b7e02   2.1s", GREEN)],
            [("  [slot 1] claim t-77d0be   flaky test", DIM)],
            [("  fail      t-77d0be   exit=1 -> failed", RED)],
            [("  3 tasks: 2 done, 1 failed, 0 pending", TEXT)],
        ],
        "hold": 12,
    },
    {
        "cmd": "handover journal tail -n 4",
        "out": [
            [("  07:31:02  claim  t-9f2c1a  slot 1", DIM)],
            [("  07:31:04  done   t-9f2c1a  run tests (1.4s)", GREEN)],
            [("  07:31:05  claim  t-77d0be  slot 1", DIM)],
            [("  07:31:06  fail   t-77d0be  exit=1 -> failed", RED)],
        ],
    },
    {
        "cmd": "handover worklog capsule t-9f2c1a",
        "out": [
            [("[Handover capsule v1 | t-9f2c1a]", PURPLE)],
            [("Goal: make the build green", TEXT)],
            [("Status: in_progress | phase: test | shift: 1", DIM)],
            [("Next actions (do them in order):", YELLOW)],
            [("1. fix the flaky lease test", TEXT)],
            [("2. rerun the matrix", TEXT)],
            [("Full log: .handover/worklog/t-9f2c1a.md", DIM)],
        ],
        "hold": 18,
    },
]


def _visible_lines() -> int:
    return (H - TOP - 18) // LINE_H


def render(lines: list[Line], typing: Line | None = None, cursor_on: bool = False) -> Image.Image:
    img = Image.new("RGB", (W, H), BG_OUT)
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([8, 8, W - 8, H - 8], radius=10, fill=WIN, outline=BORDER)
    d.rounded_rectangle([8, 8, W - 8, 42], radius=10, fill=TITLE)
    d.rectangle([8, 32, W - 8, 42], fill=TITLE)
    for i, colour in enumerate((RED, YELLOW, GREEN)):
        x = 20 + i * 18
        d.ellipse([x, 19, x + 12, 31], fill=colour)
    d.text((W / 2, 25), "handover - shift demo", font=SMALL, fill=DIM, anchor="mm")

    view = lines[-_visible_lines():]
    if typing is not None:
        view = (lines + [typing])[-_visible_lines():]

    y = TOP
    for segments in view:
        x = PAD
        for text, colour in segments:
            d.text((x, y), text, font=BODY, fill=colour)
            x += BODY.getlength(text)
        y += LINE_H

    if cursor_on:
        if typing is not None:
            x = PAD + sum(BODY.getlength(t) for t, _ in typing)
        elif view:
            x = PAD + sum(BODY.getlength(t) for t, _ in view[-1])
        else:
            x = PAD
        d.rectangle([x + 2, y - LINE_H + 4, x + 11, y - LINE_H + 19], fill=TEXT)
    return img


def build() -> list[Image.Image]:
    frames: list[Image.Image] = []
    lines: list[Line] = []

    def hold(n: int, typing: Line | None = None, blink: bool = False) -> None:
        for i in range(n):
            frames.append(render(lines, typing, blink and i % 6 < 3))

    for step in STEPS:
        cmd: str = step["cmd"]
        for n in range(4, len(cmd) + 1, 4):
            hold(1, typing=[("$ ", GREEN), (cmd[:n], TEXT)])
        lines.append([("$ ", GREEN), (cmd, TEXT)])
        hold(3, blink=True)
        for out in step.get("out", []):
            lines.append(out)
            hold(3)
        hold(step.get("hold", 6), blink=True)

    # final beat: cursor blinking on an idle screen
    hold(12, blink=True)
    return frames


def save(frames: list[Image.Image]) -> None:
    OUT_GIF.parent.mkdir(parents=True, exist_ok=True)
    base = frames[0].quantize(colors=24, method=Image.MEDIANCUT)
    converted = [f.quantize(palette=base, dither=Image.Dither.NONE) for f in frames]
    converted[0].save(
        OUT_GIF,
        save_all=True,
        append_images=converted[1:],
        duration=100,
        loop=0,
        optimize=True,
        disposal=2,
    )
    frames[len(frames) // 2].save(OUT_PNG, optimize=True)


def main() -> None:
    frames = build()
    save(frames)
    print(f"{len(frames)} frames -> {OUT_GIF} ({OUT_GIF.stat().st_size / 1024:.0f} KB)")
    print(f"poster -> {OUT_PNG}")
    # run a syntax sanity check on the package while we are here
    import handover  # noqa: F401

    print("import ok")


if __name__ == "__main__":
    main()
