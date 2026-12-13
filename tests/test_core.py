"""Benign local fixtures; no accounts, network, external artwork or third-party test framework."""
import base64
import csv
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from PIL import Image

from vttpack import budget, parser
from vttpack.errors import VTTPackError
from vttpack.pipeline import BuildConfig, build_release, inspect_path
from vttpack.pdf_tiler import compute_print_plan


def picture(size=(280, 140), fmt="PNG", mode="RGB", color="teal"):
    buf = io.BytesIO()
    Image.new(mode, size, color).save(buf, fmt)
    return buf.getvalue()


def sample():
    return {
        "format": 0.3,
        "resolution": {"map_origin": {"x": -0.5, "y": 2.25},
                       "map_size": {"x": 2, "y": 1}, "pixels_per_grid": 140},
        "line_of_sight": [[{"x": 0, "y": 2.75}, {"x": 1, "y": 2.75}]],
        "portals": [{"bounds": [{"x": 0, "y": 2.25}, {"x": 0, "y": 2.75}], "closed": False}],
        "lights": [{"position": {"x": 0.5, "y": 3}, "color": "ffaa1100"}],
        "notes": {"name": "Café", "labels": ["a", "b"]},
        "image": base64.b64encode(picture()).decode(),
    }


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.source = self.home / "maps"
        self.source.mkdir()
        self.doc = self.source / "Jetty.dd2vtt"
        self.doc.write_text(json.dumps(sample()), encoding="utf-8")
        self.out = self.home / "release"

    def build(self, targets=("uvtt_slim",), source=None, **kwargs):
        return build_release(source or self.source, self.out, BuildConfig(targets=targets, **kwargs))

    def rejects(self, code, action, status=2):
        with self.assertRaises(VTTPackError) as exc:
            action()
        self.assertEqual(exc.exception.code, code)
        self.assertEqual(exc.exception.exit_code, status)

    def no_output(self):
        self.assertFalse(self.out.exists())
        self.assertFalse(list(self.home.glob(".vttpack_stage_*")))


class BuildTests(Case):
    def test_read_only_inspection_and_pixel_geometry(self):
        before = {p: p.read_bytes() for p in self.source.iterdir()}
        m = inspect_path(self.source)["maps"][0]
        g = m["geometry"]
        self.assertEqual(g["first_los_px"], [70, 70, 210, 70])
        self.assertEqual(g["first_light_px"], [140, 105])
        self.assertEqual(g["portal_open_count"], 1)
        self.assertEqual(g["light_colors_normalized"], ["#aa1100"])
        self.assertEqual({p: p.read_bytes() for p in self.source.iterdir()}, before)
        self.no_output()

    def test_variant_inherits_exact_non_image_fields(self):
        (self.source / "Jetty_night.png").write_bytes(picture(color="navy"))
        r = self.build(uvtt_image_format="PNG")
        self.assertEqual(r["artifact_count"], 2)
        for a in r["artifacts"]:
            doc = json.loads((self.out / a["rel_path"]).read_bytes())
            encoded = doc.pop("image")
            original = sample()
            original.pop("image")
            self.assertEqual(doc, original)
            im = Image.open(io.BytesIO(base64.b64decode(encoded)))
            self.assertEqual(im.format, "PNG")
            self.assertEqual(im.getpixel((0, 0)), (0, 0, 128) if a["variant"] == "night" else (0, 128, 128))

    def test_repack_formats_and_byte_caps(self):
        for fmt in ("JPEG", "PNG", "WEBP"):
            with self.subTest(fmt=fmt):
                self.out = self.home / fmt
                a = self.build(uvtt_image_format=fmt, uvtt_max_bytes=10000)["artifacts"][0]
                raw = (self.out / a["rel_path"]).read_bytes()
                im = Image.open(io.BytesIO(base64.b64decode(json.loads(raw)["image"])))
                self.assertEqual(im.format, fmt)
                self.assertLessEqual(len(raw), 10000)
                self.assertEqual(a["byte_size"], len(raw))

    def test_cap_includes_the_json_not_only_the_image(self):
        self.rejects("ERR_BUDGET_EXCEEDED", lambda: self.build(uvtt_max_bytes=80), 3)
        self.no_output()

    def test_failed_target_leaves_no_stage(self):
        self.rejects("ERR_BUDGET_EXCEEDED", lambda: self.build(("vtt_webp", "custom"), max_bytes=1), 3)
        self.no_output()

    def test_existing_outputs_never_replaced(self):
        self.out.mkdir()
        files = {"release_manifest.json": b"keep", "sketch.txt": b"other"}
        for name, data in files.items():
            (self.out / name).write_bytes(data)
        self.rejects("ERR_OUTPUT_CONFLICT", self.build)
        self.assertEqual({p.name: p.read_bytes() for p in self.out.iterdir()}, files)

    def test_empty_folder_and_existing_file_also_rejected(self):
        self.out.mkdir()
        self.rejects("ERR_OUTPUT_CONFLICT", self.build)
        self.out = self.home / "file"
        self.out.write_bytes(b"keep")
        self.rejects("ERR_OUTPUT_CONFLICT", self.build)
        self.assertEqual(self.out.read_bytes(), b"keep")

    def test_casefold_output_collision(self):
        for suffix in ("Night.png", "night.jpg"):
            (self.source / f"Jetty_{suffix}").write_bytes(picture(fmt="PNG" if suffix.endswith("png") else "JPEG"))
        self.rejects("ERR_NAME_COLLISION", self.build)
        self.no_output()

    def test_reserved_variant_word_rejected(self):
        (self.source / "Jetty_base.png").write_bytes(picture())
        self.rejects("ERR_NAME_COLLISION", self.build)
        self.no_output()

    def test_mismatched_variant_never_printed_or_packed(self):
        (self.source / "Jetty_winter.png").write_bytes(picture(size=(281, 140)))
        self.assertEqual(inspect_path(self.source)["warning_count"], 1)
        self.rejects("ERR_VARIANT_GRID_MISMATCH", lambda: self.build(("print_letter",)), 3)
        self.no_output()

    def test_inspect_strict_warning(self):
        path = self.source / "Unlabeled.png"
        path.write_bytes(picture())
        self.rejects("ERR_STRICT_WARNINGS", lambda: inspect_path(path, BuildConfig(strict=True)), 3)

    def test_raster_only_cannot_emit_an_empty_uvtt_release(self):
        path = self.source / "Port.png"
        path.write_bytes(picture())
        self.rejects("ERR_INVALID_ARGS", lambda: self.build(source=path, ppi=140))
        self.no_output()

    def test_explicit_ppi_beats_old_filename_tag(self):
        path = self.source / "Port_4x2_70ppi.png"
        path.write_bytes(picture())
        m = inspect_path(path, BuildConfig(ppi=140))["maps"][0]
        self.assertEqual(m["map_size_sq"], [2, 1])

    def test_filename_pixel_tag_not_grid(self):
        path = self.source / "Forest_280x140.png"
        path.write_bytes(picture())
        report = inspect_path(path)
        self.assertEqual(report["maps"][0]["map_size_sq"], [2, 1])
        self.assertIn("WARN_GRID_ASSUMED", [w["code"] for w in report["warnings"]])
        self.rejects("ERR_GRID_REQUIRED", lambda: self.build(("print_letter",), path), 3)
        self.no_output()

    def test_only_relevant_profile_advisories(self):
        path = self.source / "Pass_4x2_70ppi.png"
        path.write_bytes(picture())
        self.rejects("ERR_STRICT_WARNINGS", lambda: self.build(("roll20_marketplace",), path, strict=True), 3)
        self.no_output()
        self.assertEqual(self.build(("print_letter",), path, strict=True)["status"], "PASS")

    def test_warning_strict_failure_and_wall_cleanup_opt_in(self):
        data = sample()
        line = data["line_of_sight"][0]
        line.insert(0, line[0])
        self.doc.write_text(json.dumps(data))
        self.rejects("ERR_STRICT_WARNINGS", lambda: self.build(strict=True), 3)
        self.no_output()
        for prune in (False, True):
            self.out = self.home / str(prune)
            a = self.build(prune_degenerate_walls=prune)["artifacts"][0]
            doc = json.loads((self.out / a["rel_path"]).read_bytes())
            self.assertEqual(len(doc["line_of_sight"][0]), 2 if prune else 3)

    def test_limits_can_be_checked_on_a_small_fixture(self):
        self.rejects("ERR_INPUT_TOO_LARGE", lambda: self.build(max_input_bytes=32))
        with patch.object(parser, "MAX_IMAGE_PIXELS", 800):
            self.rejects("ERR_IMAGE_TOO_LARGE", self.build)
        self.no_output()

    def test_clean_errors_for_invalid_resolution(self):
        path = self.source / "Port.png"
        path.write_bytes(picture())
        for opts in ({"grid_cols": 2}, {"grid_rows": 1}, {"ppi": 0}, {"ppi": float("inf")},
                     {"ppi": 140, "grid_cols": 2, "grid_rows": 2}):
            with self.subTest(opts=opts):
                with self.assertRaises(VTTPackError) as exc:
                    inspect_path(path, BuildConfig(**opts))
                self.assertIn(exc.exception.exit_code, (2, 3))

    def test_duplicate_field_and_invalid_image(self):
        text = self.doc.read_text()
        self.doc.write_text('{"format": 0.3,' + text[1:])
        self.rejects("ERR_INVALID_JSON", self.build)
        data = sample()
        data["image"] = "not an encoded image"
        self.doc.write_text(json.dumps(data))
        self.rejects("ERR_INVALID_IMAGE_PAYLOAD", self.build)
        self.no_output()

    def test_manifest_zip_integrity_and_repeatability(self):
        runs = []
        for run in ("a", "b"):
            self.out = self.home / run
            r = self.build(("uvtt_slim", "vtt_webp", "custom", "print_a4", "print_letter"),
                           max_bytes=5000, create_zip=True)
            with (self.out / "release_manifest.csv").open(newline="") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual(len(rows), 5)
            name = r["release_zip"]["filename"]
            raw = (self.out / name).read_bytes()
            runs.append(hashlib.sha256(raw).hexdigest())
            self.assertEqual(runs[-1], r["release_zip"]["sha256"])
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                self.assertIsNone(z.testzip())
                self.assertEqual(len(z.namelist()), 8)
                for row in rows:
                    rel = row["rel_path"]
                    self.assertEqual(z.read(rel), (self.out / rel).read_bytes())
                    self.assertEqual(hashlib.sha256(z.read(rel)).hexdigest(), row["sha256"])
                    self.assertEqual(len(z.read(rel)), int(row["byte_size"]))
        self.assertEqual(runs[0], runs[1])


class NumericTests(unittest.TestCase):
    def test_page_limit_without_materializing_tiles(self):
        with self.assertRaises(VTTPackError) as exc:
            compute_print_plan(300, 300, "letter")
        self.assertEqual(exc.exception.code, "ERR_PRINT_PAGE_LIMIT")

    def test_letter_exact_fit_and_overlap(self):
        self.assertEqual(len(compute_print_plan(7.5, 10, "letter").tiles), 1)
        p = compute_print_plan(9, 6, "letter")
        self.assertEqual([t.src_box_pt for t in p.tiles], [[0, 0, 540, 432], [522, 0, 648, 432]])

    def test_custom_quality_against_real_exhaustive_search(self):
        img = Image.linear_gradient("L").resize((120, 140)).convert("RGB")
        for fmt in ("JPEG", "WEBP"):
            lengths = {q: len(budget.encode_image_bytes(img, fmt, q)) for q in range(55, 93)}
            for q in (56, 66, 76, 92):
                cap = lengths[q]
                res = budget.export_budgeted_image(img, map_size_x=6, map_size_y=7, source_ppi=20,
                                                   cap_bytes=cap, fmt=fmt, exact_scan=True)
                self.assertEqual(res.quality, max(k for k, n in lengths.items() if n <= cap))
                self.assertLessEqual(len(res.data), cap)

    def test_transparent_areas_use_paper_white(self):
        for mode in ("LA", "RGBA"):
            img = Image.new(mode, (30, 20), 0)
            self.assertEqual(budget.flatten_to_rgb(img, (255, 255, 255)).getpixel((0, 0)), (255, 255, 255))
