"""Physical-size and tile-alignment checks, including small and edge tiles."""
from __future__ import annotations

from io import BytesIO
from math import ceil
import shutil
import subprocess
from pathlib import Path
import tempfile
import unittest

from PIL import Image, ImageDraw

from vttpack.pdf_tiler import generate_tiled_print_pdf


class PrintTests(unittest.TestCase):
    def test_narrow_last_tile_explained_on_guide(self):
        image = Image.new("RGB", (1540, 420), "teal")
        raw, _, pages = generate_tiled_print_pdf(image, map_title="Canal", map_size_x_sq=22,
                                                 map_size_y_sq=6, paper="a4", include_index=True)
        self.assertEqual(pages, 5)
        self.assertIn(b"Too narrow to label here: R1C4.", raw)
        self.assertIn(b"(R1C4) Tj", raw)

    def test_zero_margin_has_no_footer_on_the_map(self):
        raw, _, n = generate_tiled_print_pdf(Image.new("RGB", (900, 1200), "white"), map_title="Borderless",
                                              map_size_x_sq=9, map_size_y_sq=12, margin_in=0, overlap_in=0)
        self.assertEqual(n, 4)
        self.assertNotIn(b"Print at Actual Size", raw)
        self.assertNotIn(b"1.00 in / 25.4 mm", raw)

    @unittest.skipUnless(shutil.which("pdftoppm"), "Optional render checks need pdftoppm")
    def test_independent_print_coordinates(self):
        # Pixel-coded grid cells. Derive paper, crop and step independently
        # from the entered inches. Do not inspect the tool's print plan.
        shapes = [(13, 9, 0.5, 0.25), (7.5, 10, 0.5, 0.25), (22, 3, 0.5, 0.25),
                  (1, 1, 0.5, 0.25), (9, 12, 0, 0), (10, 10, 2, 0.5), (9.3, 6.7, 0.5, 0.25)]

        def color(x, y):
            return ((x * 53 + 40) % 201, (y * 83 + 40) % 201, 80 + (x + y) * 3)

        for paper, pw, ph in (("letter", 8.5, 11), ("a4", 210 / 25.4, 297 / 25.4)):
            for width, height, margin, overlap in shapes:
                with self.subTest(paper=paper, grid=(width, height)):
                    image = Image.new("RGB", (round(width*50), round(height*50)))
                    draw = ImageDraw.Draw(image)
                    for y in range(ceil(height)):
                        for x in range(ceil(width)):
                            draw.rectangle([x*50, y*50, x*50+49, y*50+49], fill=color(x, y))
                    raw, _, n = generate_tiled_print_pdf(
                        image, map_title="Measurements", map_size_x_sq=width, map_size_y_sq=height,
                        paper=paper, margin_in=margin, overlap_in=overlap)
                    uw, uh = pw - 2*margin, ph - 2*margin
                    cols = max(1, ceil((width-overlap)/(uw-overlap)))
                    rows = max(1, ceil((height-overlap)/(uh-overlap)))
                    self.assertEqual(n, cols * rows)
                    with tempfile.TemporaryDirectory() as tmp:
                        prefix = str(Path(tmp) / "sheet")
                        subprocess.run(["pdftoppm", "-r", "72", "-", prefix],
                                       input=raw, capture_output=True, check=True)
                        for index, file in enumerate(sorted(Path(tmp).glob("sheet*.ppm"))):
                            with Image.open(file) as tile:
                                col, row = index % cols, index // cols
                                start_x = col*(uw-overlap)
                                start_y = row*(uh-overlap)
                                end_x = min(width, start_x+uw)
                                end_y = min(height, start_y+uh)
                                samples = 0
                                for i in range(ceil(width)):
                                    for j in range(ceil(height)):
                                        left, right = max(i, start_x), min(i+1, end_x)
                                        top, bottom = max(j, start_y), min(j+1, end_y)
                                        if min(right-left, bottom-top) < 0.21:
                                            continue
                                        x = int((margin+(left+right)/2-start_x)*72)
                                        y = int((margin+(top+bottom)/2-start_y)*72)
                                        actual = tile.getpixel((x, y))
                                        self.assertLessEqual(max(abs(a-b) for a, b in zip(actual, color(i, j))), 12)
                                        samples += 1
                                self.assertGreater(samples, 0)
                                if not margin:
                                    # Last full row of the first sheet used to have a text overlay.
                                    if index == 0:
                                        values = [tile.getpixel((x, tile.height-14)) for x in range(12, 61)]
                                        self.assertTrue(all(max(abs(a-b) for a, b in zip(val, color(0, (tile.height-14)//72))) <= 12
                                                            for val in values))
                        self.assertEqual(len(list(Path(tmp).glob("sheet*.ppm"))), n)

    @unittest.skipUnless(shutil.which("pdftoppm"), "Optional render checks need pdftoppm")
    def test_rendered_transparency_is_paper(self):
        image = Image.new("RGBA", (80, 80), (15, 40, 60, 0))
        raw, _, _ = generate_tiled_print_pdf(image, map_title="Clear", map_size_x_sq=1, map_size_y_sq=1)
        proc = subprocess.run(["pdftoppm", "-r", "72", "-singlefile", "-"],
                              input=raw, capture_output=True, check=True)
        self.assertEqual(Image.open(BytesIO(proc.stdout)).getpixel((72, 72)), (255, 255, 255))
