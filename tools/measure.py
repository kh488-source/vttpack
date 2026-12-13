"""Independent file-level checks for the documented Tidegate example.

Requires Pillow and the pdftoppm CLI. Optional pypdf adds strict parsing.
This script never imports vttpack or uses its tile plan as a geometry oracle.
"""
from __future__ import annotations

import argparse
import base64
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import subprocess
import zipfile

from PIL import Image

try:
    from pypdf import PdfReader
except ImportError:
    PdfReader = None

SOURCE = Path(__file__).resolve().parents[1] / "examples" / "maps"


def require(condition, details):
    if not condition:
        raise ValueError(details)


def render(pdf, page, dpi):
    proc = subprocess.run(["pdftoppm", "-singlefile", "-f", str(page), "-l", str(page),
                           "-r", str(dpi), "-png", str(pdf)], capture_output=True, check=True)
    image = Image.open(BytesIO(proc.stdout))
    image.load()
    return image


def ticks(image, y, x1, x2, *, vertical=False):
    # Read the raster directly, grouping adjacent dark pixels by stroke.
    runs = []
    for x in range(x1, x2):
        pos = (y, x) if vertical else (x, y)
        if max(image.getpixel(pos)) < 115:
            if not runs or x > runs[-1][-1] + 1:
                runs.append([])
            runs[-1].append(x)
    return [(r[0] + r[-1]) / 2 for r in runs]


def distance(points, expected_count):
    require(len(points) == expected_count, f"Expected {expected_count} marks; found {points}")
    return round(points[-1] - points[0], 1)


def measure_calibration(image):
    scale = 300 / 72

    def x(pt):
        return round(scale * pt)

    def y(pt):
        return image.height - x(pt)

    measurements = {
        "square_width": distance(ticks(image, y(65), x(34), x(113)), 2),
        "square_height": distance(ticks(image, x(42), y(132), y(51), vertical=True), 2),
        "three_inches": distance(ticks(image, y(106), x(170), x(396)), 7),
        "fifty_mm": distance(ticks(image, y(60), x(170), x(324)), 6),
    }
    for key, expected in (("square_width", 300), ("square_height", 300),
                          ("three_inches", 900), ("fifty_mm", 300 * 50 / 25.4)):
        require(abs(measurements[key] - expected) <= 2, f"{key}: {measurements[key]} vs {expected}")
    return measurements


def check_pdf(pdf, original, paper):
    sheet = (612.0, 792.0) if paper == "letter" else (210 * 72 / 25.4, 297 * 72 / 25.4)
    if PdfReader:
        reader = PdfReader(pdf, strict=True)
        require(len(reader.pages) == 3, "Expected guide and two tiles.")
        for page in reader.pages:
            require(abs(float(page.mediabox.width) - sheet[0]) < 0.01 and
                    abs(float(page.mediabox.height) - sheet[1]) < 0.01, "Unexpected MediaBox.")
            page.get_contents().get_data()
    calibration = measure_calibration(render(pdf, 1, 300))
    tile_measurements = []
    # Full-size map is 9 in wide. First tile spans the page less 1 in for
    # margins. The next tile starts one quarter inch before that edge.
    first_width = sheet[0] / 72 - 1
    for page, start, end in ((2, 0, first_width), (3, first_width - 0.25, 9)):
        tile = render(pdf, page, 144)
        require(abs(tile.width - sheet[0] * 2) <= 1 and abs(tile.height - sheet[1] * 2) <= 1,
                "Incorrect physical paper dimensions.")
        bar = distance(ticks(tile, 36, tile.width - 250, tile.width - 75), 3)
        require(abs(bar - 144) <= 2, f"Ruler length: {bar}")
        measured = 0
        for row in range(6):
            for col in range(9):
                # Off-center points avoid line art and border antialiasing.
                sx, sy = col + 0.32, row + 0.34
                if not start + 0.04 < sx < end - 0.04:
                    continue
                px, py = int((sx - start + 0.5) * 144), int((sy + 0.5) * 144)
                src = original.crop((int(sx*140)-3, int(sy*140)-3, int(sx*140)+4, int(sy*140)+4)).resize((1, 1))
                dst = tile.crop((px-3, py-3, px+4, py+4)).resize((1, 1))
                error = max(abs(a-b) for a, b in zip(src.getpixel((0, 0)), dst.getpixel((0, 0))))
                require(error <= 45, f"Tile alignment: page {page}, x={sx} y={sy}, error={error}")
                measured += 1
        require(measured > 0, "No tile samples.")
        tile_measurements.append({"page": page, "ruler_px_at_144dpi": bar, "map_color_checks": measured})
    return {"paper": paper, "calibration_px_at_300dpi": calibration, "tiles": tile_measurements}


def check_jpeg(image, jpeg):
    # Exhaustive comparator, without calling the implementation's search.
    quality_bytes = {}
    for q in range(55, 93):
        buf = BytesIO()
        image.save(buf, format="JPEG", optimize=True, quality=q, subsampling=2)
        quality_bytes[q] = buf.getvalue()
    quality = max(q for q, data in quality_bytes.items() if len(data) <= 120_000)
    require(jpeg.read_bytes() == quality_bytes[quality], "JPEG differs from best passing local encode.")
    return {"highest_passing_q": quality, "jpeg_bytes": jpeg.stat().st_size,
            "q92_bytes": len(quality_bytes[92]), "tested_qualities": len(quality_bytes)}


def check_demo(directory):
    base = json.loads((SOURCE / "Tidegate.dd2vtt").read_bytes())
    source_image = Image.open(BytesIO(base64.b64decode(base.pop("image"))))
    night = Image.open(SOURCE / "Tidegate_dusk.png")
    result = {"strict_pypdf": PdfReader is not None, "variants": []}
    for name, image in (("Tidegate", source_image), ("Tidegate_dusk", night)):
        out = directory / "uvtt_slim" / (name + ".dd2vtt")
        doc = json.loads(out.read_bytes())
        art = Image.open(BytesIO(base64.b64decode(doc.pop("image"), validate=True)))
        require(doc == base, "Non-image UVTT metadata drifted.")
        require(art.size == (1260, 840) and art.mode == image.mode and art.tobytes() == image.tobytes(),
                "Repacked PNG differs from source pixels.")
        require([art.getpixel(xy) for xy in ((455, 315), (805, 525))] == [(255, 249, 202)] * 2,
                "Surveyed lamp positions differ.")
        require(art.getpixel((385, 190)) == art.getpixel((875, 190)), "Wall reference points differ.")
        jpeg = directory / "roll20_web_fast" / (name + "_9x6_140px.jpg")
        outputs = {"map": name, "whole_uvtt_bytes": out.stat().st_size, "jpeg": check_jpeg(image, jpeg), "pdf": []}
        for paper in ("letter", "a4"):
            pdf = directory / ("print_" + paper) / f"{name}_{paper}_1in_tiled.pdf"
            outputs["pdf"].append(check_pdf(pdf, image, paper))
        result["variants"].append(outputs)

    with zipfile.ZipFile(directory / "Tidegate_release.zip") as z:
        require(z.testzip() is None, "ZIP CRC failure.")
        names = z.namelist()
        expected = sorted(str(p.relative_to(directory)) for p in directory.rglob("*")
                          if p.is_file() and not p.name.endswith((".zip", ".zip.sha256")))
        require(names == expected and len(names) == 13, "Unexpected ZIP inventory.")
        for name in expected:
            require(z.read(name) == (directory / name).read_bytes(), "ZIP member mismatch.")
        result["matching_archive_members"] = len(names)
    result["zip_sha256"] = sha256((directory / "Tidegate_release.zip").read_bytes()).hexdigest()
    result["status"] = "PASS"
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("demo", type=Path, help="The complete build directory, using the README options.")
    print(json.dumps(check_demo(parser.parse_args().demo), indent=2))
