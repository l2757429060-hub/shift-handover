"""Render docs/demo.gif: four failures that the library actually handles.

Run: python tools/make_demo_gif.py
Requires Pillow (dev-only). The GIF is committed so contributors do not need it.
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

W, H = 860, 560
PAD = 22
LINE_H = 21
TOP = 58
BAR_H = 78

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
SMALL = ImageFont.truetype(str(FONT_DIR / "consolab.ttf"), 12)
NOTE = ImageFont.truetype(str(FONT_DIR / "consola.ttf"), 13)

ROOT = Path(__file__).resolve().parents[1]
OUT_GIF = ROOT / "docs" / "demo.gif"
OUT_PNG = ROOT / "docs" / "demo.png"

Line = list[tuple[str, str]]

CHAPTERS: list[dict] = [
    {
        "title": "1. a worker dies mid-task",
        "note": "The task stays in_progress, not vanished. When the lease expires it goes back to the pool.",
        "steps": [
            {
                "cmd": 'handover add "migrate users" -- python migrate.py',
                "out": [[("t-8c1d02", CYAN)]],
            },
            {
                "cmd": "handover run --max-parallel 1",
                "out": [
                    [("  [slot 1] claim t-8c1d02   migrate users", DIM)],
                    [("  ... backfilled 40% ...", DIM)],
                    [("  worker killed (SIGKILL)  task: in_progress", RED)],
                ],
            },
        ],
    },
    {
        "title": "2. the next process resumes from a capsule",
        "note": "No context, no memory. It reads one file: what was done, what is next. No rework.",
        "steps": [
            {
                "cmd": "handover worklog capsule t-8c1d02",
                "out": [
                    [("[Handover capsule v1 | t-8c1d02]", PURPLE)],
                    [("Goal: migrate the users table", TEXT)],
                    [("Done: column added, 40% backfilled", TEXT)],
                    [("Next actions (do them in order):", YELLOW)],
                    [("1. backfill the remaining rows", TEXT)],
                    [("2. verify row counts", TEXT)],
                    [("Full log: .handover/worklog/t-8c1d02.md", DIM)],
                ],
                "hold": 14,
            },
        ],
    },
    {
        "title": "3. two writers, one lock",
        "note": "One agent holds the repo lock. The other times out with a clear message instead of overwriting.",
        "steps": [
            {
                "cmd": "handover lock --by agent-b",
                "out": [[('{"ok": true, "holder": "agent-b", "pid": 4242}', GREEN)]],
            },
            {
                "cmd": "handover lock --by agent-c --wait 0",
                "out": [[("LOCK_TIMEOUT: held by agent-b (pid 4242)", RED)]],
                "hold": 12,
            },
        ],
    },
    {
        "title": "4. push: verify, do not trust",
        "note": "A failed push goes to an outbox and is not reported as success. Success means remote SHA == local HEAD.",
        "steps": [
            {
                "cmd": "handover push --branch main",
                "out": [[('{"ok": false, "class": "NETWORK_DOWN", "outbox": ".handover/outbox/1796_a1b2.json"}', RED)]],
            },
            {
                "cmd": "handover push --branch main",
                "out": [
                    [('{"ok": true, "branch": "main",', GREEN)],
                    [(' "proof": {"local": "a1b2c3d", "remote": "a1b2c3d"}}', GREEN)],
                ],
                "hold": 16,
            },
        ],
    },
]


def _content_bottom() -> int:
    return H - BAR_H - 10


def _visible_lines() -> int:
    return (_content_bottom() - TOP) // LINE_H


def _wrap(text: str, font: ImageFont.FreeTypeFont, width: float) -> list[str]:
    words = text.split()
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if font.getlength(candidate) <= width:
            current = candidate
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def render(
    lines: list[Line],
    note: str,
    chapter: str,
    typing: Line | None = None,
    cursor_on: bool = False,
) -> Image.Image:
    img = Image.new("RGB", (W, H), BG_OUT)
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([8, 8, W - 8, H - 8], radius=10, fill=WIN, outline=BORDER)
    d.rounded_rectangle([8, 8, W - 8, 42], radius=10, fill=TITLE)
    d.rectangle([8, 32, W - 8, 42], fill=TITLE)
    for i, colour in enumerate((RED, YELLOW, GREEN)):
        x = 20 + i * 18
        d.ellipse([x, 19, x + 12, 31], fill=colour)
    d.text((W / 2, 25), f"handover - shift demo  |  {chapter}", font=SMALL, fill=DIM, anchor="mm")

    view = (lines + ([typing] if typing is not None else []))[-_visible_lines():]
    y = TOP
    for segments in view:
        x = PAD
        for text, colour in segments:
            d.text((x, y), text, font=BODY, fill=colour)
            x += BODY.getlength(text)
        y += LINE_H

    if cursor_on:
        if typing is not None:
            cx = PAD + sum(BODY.getlength(t) for t, _ in typing)
        elif view:
            cx = PAD + sum(BODY.getlength(t) for t, _ in view[-1])
        else:
            cx = PAD
        d.rectangle([cx + 2, y - LINE_H + 4, cx + 10, y - LINE_H + 18], fill=TEXT)

    # bottom strip: why this matters
    bar_top = H - BAR_H
    d.rectangle([8, bar_top, W - 8, H - 8], fill=TITLE)
    d.line([8, bar_top, W - 8, bar_top], fill=BORDER)
    d.text((PAD, bar_top + 9), "WHY IT MATTERS", font=SMALL, fill=YELLOW)
    note_lines = _wrap(note, NOTE, W - 2 * PAD)[:2]
    ny = bar_top + 27
    for text in note_lines:
        d.text((PAD, ny), text, font=NOTE, fill=TEXT)
        ny += 18
    return img


def build() -> list[Image.Image]:
    frames: list[Image.Image] = []
    lines: list[Line] = []
    note = CHAPTERS[0]["note"]
    chapter = "1/4"

    def hold(n: int, typing: Line | None = None, blink: bool = False) -> None:
        for i in range(n):
            frames.append(render(lines, note, chapter, typing, blink and i % 6 < 3))

    for idx, section in enumerate(CHAPTERS, start=1):
        note = section["note"]
        chapter = f"{idx}/4"
        lines.clear()
        lines.append([(f"── {section['title']} ", YELLOW)])
        hold(8, blink=True)
        for step in section["steps"]:
            cmd: str = step["cmd"]
            for n in range(5, len(cmd) + 1, 5):
                hold(1, typing=[("$ ", GREEN), (cmd[:n], TEXT)])
            lines.append([("$ ", GREEN), (cmd, TEXT)])
            hold(3, blink=True)
            for out in step.get("out", []):
                lines.append(out)
                hold(3)
            hold(step.get("hold", 8), blink=True)

    hold(16, blink=True)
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
    frames[len(frames) * 2 // 3].save(OUT_PNG, optimize=True)


def main() -> None:
    frames = build()
    save(frames)
    size_kb = OUT_GIF.stat().st_size / 1024
    print(f"{len(frames)} frames -> {OUT_GIF} ({size_kb:.0f} KB)")
    print(f"poster -> {OUT_PNG}")


if __name__ == "__main__":
    main()
