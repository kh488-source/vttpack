"""Regenerate the Tidegate test map and a dimension-matched dusk variant.

All coordinates are in squares. Both the drawing and UVTT model use the
same surveyed points. No fonts, downloaded artwork or private world data.
"""
from __future__ import annotations

import argparse
import base64
import io
import json
from pathlib import Path
from random import Random

from PIL import Image, ImageDraw

COLS, ROWS, PPI = 9, 6, 140
ORIGIN = (2.5, -1.25)
WALLS = [
    [(2.75, 2.5), (2.75, 0.5), (0.5, 0.5), (0.5, 5.5), (2.75, 5.5), (2.75, 3.5)],
    [(6.25, 3.5), (6.25, 5.5), (8.5, 5.5), (8.5, 0.5), (6.25, 0.5), (6.25, 2.5)],
]
RAILS = [[(3, 2), (6, 2)], [(3, 4), (6, 4)]]
DOORS = [(2.75, False), (6.25, True)]
LIGHTS = [(3.25, 2.25), (5.75, 3.75)]


def point(x, y):
    return {"x": ORIGIN[0] + x, "y": ORIGIN[1] + y}


def pixels(x, y):
    return round(x * PPI), round(y * PPI)


def draw_map(dusk=False):
    sea, deep, foam, sand, tile, pale, trim, ink, floor, copper, wood, gold = (
        ("#214560", "#182d47", "#427693", "#5c6172", "#696a7b", "#8694a2",
         "#374155", "#181e32", "#424a60", "#985c4b", "#73534f", "#d29d59")
        if dusk else
        ("#287e87", "#185364", "#5cadad", "#c5ad8f", "#d2bea1", "#eddac0",
         "#796554", "#30383b", "#ac8a68", "#b35e38", "#915334", "#edb959")
    )
    rng = Random(407)
    img = Image.new("RGB", pixels(COLS, ROWS), deep)
    draw = ImageDraw.Draw(img)

    def box(x, y, w, h, color, border=None, width=2):
        draw.rectangle((pixels(x, y), pixels(x + w, y + h)), color, border, width)

    def line(points, color, width=2):
        draw.line([pixels(*p) for p in points], color, width=width, joint="curve")

    def ring(x, y, r, color, border=None, width=2):
        draw.ellipse((pixels(x - r, y - r), pixels(x + r, y + r)), color, border, width)

    def stonebank(x):
        for i in range(12):
            for j in range(-1, 6):
                left = max(x, x + j * 0.6 + (i % 2) * 0.3)
                right = min(x + 3, x + (j + 1) * 0.6 + (i % 2) * 0.3)
                if right <= left:
                    continue
                box(left, i / 2, right - left, 0.5, rng.choice((sand, tile)), trim)
                line([(left + 0.02, i / 2 + 0.02), (right - 0.025, i / 2 + 0.02)], pale)

    box(3.12, 0, 2.76, 6, sea)
    for _ in range(270):
        x, y = rng.uniform(3.11, 5.76), rng.uniform(0, ROWS)
        length = rng.uniform(0.045, 0.19)
        line([(x, y), (x + length, y - 0.02)], rng.choice([foam, deep]), rng.choice([1, 2, 3]))
    for x in (0, 6):
        stonebank(x)

    for x in (0.5, 6.25):
        box(x, 0.5, 2.25, 5, floor)
        for i in range(20):
            y = 0.5 + i * 0.25
            line([(x, y), (x + 2.25, y)], trim)
            x_join = x + 0.36 + (i % 3) * 0.62
            line([(x_join, y), (x_join, y + 0.25)], trim)
        # Four side niches, beds of rushes, a grate and a worktable.
        for yy in (0.8, 4.32):
            box(x + 0.26, yy, 1.72, 0.84, ink, trim, 4)
            for step in range(9):
                xx = x + 0.36 + step * 0.19
                line([(xx, yy + 0.1), (xx, yy + 0.74)], wood, 9)
            box(x + 0.3, yy + 0.14, 1.62, 0.52, copper, ink, 4)
            box(x + 0.37, yy + 0.21, 1.48, 0.38, wood, gold)
            for t in (0.51, 1.72):
                ring(x + t, yy + 0.4, 0.046, gold, ink)
        ring(x + 1.12, 3, 0.68, trim, ink, 4)
        ring(x + 1.12, 3, 0.58, sea, pale, 4)
        ring(x + 1.12, 3, 0.44, deep, foam)
        for dx, dy in ((0.16, 0.14), (-0.15, -0.1), (0.05, -0.23)):
            ring(x + 1.12 + dx, 3 + dy, 0.07, gold, wood, 3)

    # Wooden span with a brass star at its center.
    box(3, 2, 3, 2, ink)
    for col in range(12):
        x = 3 + col * 0.25
        box(x, 2, 0.245, 2, wood if col % 3 else copper, ink)
        line([(x + 0.03, 2.04), (x + 0.03, 3.96)], floor, 3)
        for y in (2.12, 3.88):
            ring(x + 0.13, y, 0.023, gold, ink, 1)
    ring(4.5, 3, 0.71, ink, gold, 5)
    ring(4.5, 3, 0.55, deep, pale)
    for dx, dy in ((1, 0), (0, 1), (-1, 0), (0, -1)):
        tip = pixels(4.5 + 0.65 * dx, 3 + 0.65 * dy)
        for side in (-1, 1):
            wing = pixels(4.5 + side * dy * 0.18, 3 - side * dx * 0.18)
            draw.polygon([pixels(4.5, 3), tip, wing], fill=gold if side < 0 else copper)
    ring(4.5, 3, 0.07, pale, ink)

    # Reference grid remains visible on virtual and printed maps.
    for x in range(1, COLS):
        line([(x, 0), (x, ROWS)], trim if x not in (4, 5) else deep, 2)
    for y in range(1, ROWS):
        line([(0, y), (COLS, y)], trim, 2)
    for wall in WALLS + RAILS:
        for width, color in ((27, ink), (19, trim), (11, tile)):
            line(wall, color, width)
        for x, y in wall:
            box(x - 0.115, y - 0.115, 0.23, 0.23, trim, ink, 4)
            box(x - 0.053, y - 0.053, 0.106, 0.106, pale, ink)
    for x, closed in DOORS:
        if closed:
            box(x - 0.07, 2.58, 0.14, 0.84, copper, ink, 4)
            for i in range(3):
                ring(x, 2.72 + i * 0.28, 0.034, gold)
        else:
            box(x - 0.93, 2.5, 0.83, 0.115, copper, ink, 4)
    for x, y in LIGHTS:
        for radius, color in ((0.18, ink), (0.145, copper), (0.105, "#fbac3c"), (0.07, "#fff9ca")):
            ring(x, y, radius, color)
    return img


def document(image):
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return {
        "format": 0.3,
        "resolution": {"map_origin": point(0, 0), "map_size": {"x": COLS, "y": ROWS},
                       "pixels_per_grid": PPI},
        "line_of_sight": [[point(*p) for p in wall] for wall in WALLS],
        "objects_line_of_sight": [[point(*p) for p in rail] for rail in RAILS],
        "portals": [{"bounds": [point(x, 2.5), point(x, 3.5)], "closed": closed,
                     "position": point(x, 3), "rotation": 0} for x, closed in DOORS],
        "lights": [{"position": point(x, y), "range": 2, "intensity": 0.7,
                    "color": "ffffbf56", "shadows": True} for x, y in LIGHTS],
        "environment": {"baked_lighting": False, "ambient_light": "ffffffff"},
        "image": base64.b64encode(buf.getvalue()).decode("ascii"),
    }


def main():
    args = argparse.ArgumentParser(description="Generate the two Tidegate fixtures in a new directory.")
    args.add_argument("output", type=Path)
    target = args.parse_args().output
    target.mkdir()
    doc = document(draw_map())
    with (target / "Tidegate.dd2vtt").open("x", encoding="utf-8") as file:
        json.dump(doc, file, indent=2, sort_keys=True)
        file.write("\n")
    with (target / "Tidegate_dusk.png").open("xb") as file:
        draw_map(dusk=True).save(file, format="PNG")


if __name__ == "__main__":
    main()
