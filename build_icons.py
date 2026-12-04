#!/usr/bin/env python3
"""Subset the official Phosphor Regular font for Waybar and GTK. Requires fonttools.

Input: package/src/regular/Phosphor.ttf from @phosphor-icons/web 2.1.2:
https://registry.npmjs.org/@phosphor-icons/web/-/web-2.1.2.tgz
See assets/phosphor/LICENSE.
"""

import argparse
from pathlib import Path

from fontTools import subset
from fontTools.ttLib import TTFont

ICONS = (
    0xE2F0,  # menu
    0xE0DA,  # Bluetooth
    0xE0BE, 0xE0C4, 0xE0C6, 0xE0C2, 0xE0C0,  # battery levels
    0xE4F0, 0xE4EC, 0xE4EE, 0xE4EA, 0xE4F2,  # Wi-Fi levels and off
    0xE44A, 0xE45C,  # audio and mute
    0xE13A, 0xE136,  # disclosure chevrons
)


def build(source, output):
    options = subset.Options()
    options.name_IDs = ["*"]
    with TTFont(source) as font:
        missing = set(ICONS) - font.getBestCmap().keys()
        if missing:
            raise ValueError(f"Missing Phosphor glyphs: {', '.join(f'U+{point:04X}' for point in sorted(missing))}")
        subsetter = subset.Subsetter(options)
        subsetter.populate(unicodes=ICONS)
        subsetter.subset(font)
        font.save(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    build(args.source, args.output)
