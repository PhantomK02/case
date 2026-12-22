"""Make docs/demo.gif, the recording of `case.py demo` that the README shows.

    pip install -e .[gif]
    python scripts/record_demo.py [--out docs/demo.gif] [--font FILE.ttf]

It runs the real demo and draws what it prints, with its colours, as a terminal. Only the pauses are made up, so that
there is time to read. Run it again when the output of the demo changes.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from contextlib import redirect_stdout
from pathlib import Path

from case_core import ENGINE, CaseError
from demo import run_demo

FONTS = ["C:/Windows/Fonts/CascadiaMono.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
         "/System/Library/Fonts/Menlo.ttc"]
FONT_SIZE, LINE_HEIGHT, ROWS, COLUMNS, MARGIN = 17, 24, 25, 101, 18
BACKGROUND, TEXT, STRONG = (13, 17, 23), (201, 209, 217), (240, 246, 252)
COLORS = {"31": (255, 123, 114), "32": (86, 211, 100), "36": (86, 212, 221)}
ESCAPE = re.compile(r"\033\[[\d;]*m")


class Recorder:
    """A stdout that says it is a terminal and keeps each flushed piece of text."""

    encoding = "utf-8"

    def __init__(self):
        self.chunks: list[str] = []
        self.pending = ""

    def isatty(self) -> bool:
        return True

    def write(self, text: str) -> int:
        self.pending += text
        return len(text)

    def flush(self) -> None:
        if self.pending:
            self.chunks.append(self.pending)
            self.pending = ""


class Screen:
    """The lines printed so far: each character with its colour and whether it is bold."""

    def __init__(self):
        self.lines: list[list[tuple[str, tuple, bool]]] = [[]]
        self.color, self.bold = TEXT, False

    def feed(self, text: str) -> None:
        for piece in re.split(r"(\033\[[\d;]*m|\n)", text):
            if piece == "\n":
                self.lines.append([])
            elif piece.startswith("\033"):
                for code in piece[2:-1].split(";"):
                    self.style(code)
            else:
                self.lines[-1] += [(char, self.color, self.bold) for char in piece]

    def style(self, code: str) -> None:
        if code == "1":
            self.bold = True
            self.color = STRONG if self.color == TEXT else self.color
        elif code in COLORS:
            self.color = COLORS[code]
        else:
            self.color, self.bold = TEXT, False

    def visible(self) -> list[list[tuple[str, tuple, bool]]]:
        lines = self.lines if self.lines[-1] else self.lines[:-1]
        return lines[-ROWS:]


def reading_time(chunk: str) -> int:
    """Milliseconds a piece of text stays before the next one appears."""
    text = ESCAPE.sub("", chunk).strip()
    if text.startswith("$ "):
        return 700
    if re.match(r"\d\. ", text):
        return 900
    return max(400, min(2900, 300 + 115 * len(text.split())))


def record() -> list[str]:
    os.environ.pop("NO_COLOR", None)  # the recording needs the colours
    recorder = Recorder()
    with redirect_stdout(recorder):
        run_demo()
    recorder.flush()
    return recorder.chunks


def load_fonts(path: str | None):
    from PIL import ImageFont
    found = next((f for f in ([path] if path else FONTS) if Path(f).is_file()), None)
    if not found:
        raise CaseError("no monospaced font found: give one with --font FILE.ttf")
    regular, bold = ImageFont.truetype(found, FONT_SIZE), ImageFont.truetype(found, FONT_SIZE)
    try:
        regular.set_variation_by_name("Regular")
        bold.set_variation_by_name("Bold")
    except (OSError, ValueError):
        pass  # not a variable font: bold text is only told apart by its colour
    return regular, bold


def render(chunks: list[str], out: Path, font: str | None = None) -> float:
    """Write the GIF and return its length in seconds."""
    from PIL import Image, ImageDraw
    regular, bold = load_fonts(font)
    cell = regular.getlength("M")
    size = int(cell * COLUMNS + 2 * MARGIN), LINE_HEIGHT * ROWS + 2 * MARGIN
    screen, frames, times = Screen(), [], []

    def snapshot(milliseconds: int) -> None:
        image = Image.new("RGB", size, BACKGROUND)
        draw = ImageDraw.Draw(image)
        for y, line in enumerate(screen.visible()):
            if len(line) > COLUMNS:
                raise CaseError(f"a line of the demo is longer than {COLUMNS} columns")
            for x, (char, color, strong) in enumerate(line):
                if char != " ":
                    draw.text((MARGIN + x * cell, MARGIN + y * LINE_HEIGHT), char, font=bold if strong else regular,
                              fill=color)
        frames.append(image)
        times.append(milliseconds)

    screen.feed("\033[1m$ python scripts/case.py demo\033[0m\n")
    snapshot(1000)
    for chunk in chunks:
        screen.feed(chunk)
        snapshot(reading_time(chunk))
    times[-1] = 4000

    # one palette for every frame, from three that between them have all the colours
    sample = Image.new("RGB", (size[0], size[1] * 3))
    for i, frame in enumerate((frames[min(5, len(frames) - 1)], frames[len(frames) // 2], frames[max(-6, -len(frames))])):
        sample.paste(frame, (0, size[1] * i))
    palette = sample.quantize(48, dither=Image.Dither.NONE)
    first, *rest = [frame.quantize(palette=palette, dither=Image.Dither.NONE) for frame in frames]
    first.save(out, save_all=True, append_images=rest, duration=times, loop=0, optimize=True, disposal=1)
    return sum(times) / 1000


def main() -> int:
    parser = argparse.ArgumentParser(description="Record `case.py demo` as a GIF.")
    parser.add_argument("--out", type=Path, default=ENGINE / "docs" / "demo.gif")
    parser.add_argument("--font", help="a monospaced .ttf font")
    args = parser.parse_args()
    try:
        import PIL  # noqa: F401  (before the demo runs, not after)
    except ImportError:
        print("Pillow is missing: pip install -e .[gif]", file=sys.stderr)
        return 2
    try:
        seconds = render(record(), args.out, args.font)
    except CaseError as error:
        print(error, file=sys.stderr)
        return 2
    print(f"{args.out}: {seconds:.0f} s, {args.out.stat().st_size // 1024} KB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
