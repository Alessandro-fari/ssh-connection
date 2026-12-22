#!/usr/bin/env python3
"""
Tests for the pane animation (gui/transition.py): the cuts that rebuild a row at
any width in between. Pure PIL: no window is opened.

Run:  py tests/test_transition.py
"""

import sys
from pathlib import Path

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root / "src"))

from PIL import Image, ImageDraw

from ssh_connection.gui.transition import seams

PASSED, FAILED = [], []


def check(name, condition, detail=""):
    (PASSED if condition else FAILED).append(name)
    print(f"  {'OK' if condition else 'FAIL'}  {name}  {'' if condition else detail}")


def row(width, *boxes):
    """A one pixel high picture: background with (x0, x1, colour) runs."""
    im = Image.new("RGB", (width, 1), "black")
    draw = ImageDraw.Draw(im)
    for x0, x1, colour in boxes:
        draw.line([(x0, 0), (x1 - 1, 0)], fill=colour)
    return im


def widened(narrow, wide, cuts):
    """The row with every gap fully open: it has to be the wide picture."""
    out = Image.new("RGB", wide.size)
    done = put = grown = 0
    for k, grows in cuts:
        out.paste(narrow.crop((done, 0, k, 1)), (put, 0))
        put += k - done
        out.paste(wide.crop((k + grown, 0, k + grown + grows, 1)), (put, 0))
        put, grown, done = put + grows, grown + grows, k
    out.paste(narrow.crop((done, 0, narrow.width, 1)), (put, 0))
    return out


def one_row(narrow, wide):
    (_, _, cuts), = seams(narrow, wide)
    return cuts


def test_one_gap():
    print("\n[1] Left and right anchored content: one gap")
    narrow = row(100, (5, 30, "white"), (70, 95, "blue"))
    wide = row(160, (5, 30, "white"), (130, 155, "blue"))
    cuts = one_row(narrow, wide)
    check("one cut", cuts is not None and len(cuts) == 1, str(cuts))
    check("between the two", cuts and 30 <= cuts[0][0] <= 70, str(cuts))
    check("rebuilds the wide row", cuts and widened(narrow, wide, cuts).tobytes() == wide.tobytes())


def test_two_columns():
    print("\n[2] Two columns growing 3:2: two gaps")
    narrow = row(105, (5, 45, "white"), (55, 70, "red"), (90, 100, "blue"))
    wide = row(205, (5, 45, "white"), (115, 130, "red"), (190, 200, "blue"))
    cuts = one_row(narrow, wide)
    check("two cuts", cuts is not None and len(cuts) == 2, str(cuts))
    check("each column takes its share", cuts and [g for _, g in cuts] == [60, 40], str(cuts))
    check("rebuilds the wide row", cuts and widened(narrow, wide, cuts).tobytes() == wide.tobytes())


def test_no_seam():
    print("\n[3] Unrelated rows are cross-faded")
    check("no cut", one_row(row(50, (0, 50, "white")), row(80, (0, 80, "red"))) is None)


def main():
    test_one_gap()
    test_two_columns()
    test_no_seam()
    print(f"\n{len(PASSED)} passed, {len(FAILED)} failed")
    if FAILED:
        sys.exit(1)


if __name__ == "__main__":
    main()
