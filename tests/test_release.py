"""Exercise the CLI and fresh-only, bounded release behavior."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch
import zipfile

from PIL import Image

from test_core import Case, picture, sample
from vttpack import limits
from vttpack.cli import main
from vttpack.errors import VTTPackError
from vttpack.jsonio import read_json
from vttpack.pipeline import BuildConfig, build_release, inspect_path
from vttpack.verify import verify_release

ROOT = Path(__file__).resolve().parents[1]


class FilesystemTests(Case):
    def test_parallel_claim_does_not_replace_other_owner(self):
        from vttpack.security import output_staging
        with self.assertRaises(VTTPackError) as exc:
            with output_staging(self.out) as stage:
                (stage / "new.txt").write_text("staged")
                self.out.mkdir()
                (self.out / "private.txt").write_text("other")
        self.assertEqual(exc.exception.code, "ERR_OUTPUT_CONFLICT")
        self.assertEqual([p.name for p in self.out.iterdir()], ["private.txt"])

    def test_failed_staged_verification_does_not_publish(self):
        with patch("vttpack.pipeline.verify_release", side_effect=VTTPackError("ERR_VERIFY", "mismatch", 3)):
            self.rejects("ERR_VERIFY", self.build, 3)
        self.no_output()

    def test_interrupted_write_cleanup(self):
        link = os.link
        attempt = 0

        def fail_second(*args):
            nonlocal attempt
            attempt += 1
            if attempt == 2:
                raise OSError("simulated interrupted local write")
            return link(*args)

        with patch("vttpack.security.os.link", side_effect=fail_second):
            with self.assertRaises(OSError):
                self.build(create_zip=True)
        self.assertEqual(attempt, 2)
        self.no_output()

    def test_linked_input_and_linked_output_parent_not_accepted(self):
        linked = self.home / "linked"
        linked.symlink_to(self.source, target_is_directory=True)
        self.rejects("ERR_UNSAFE_PATH", lambda: inspect_path(linked))
        self.rejects("ERR_UNSAFE_PATH", lambda: build_release(self.doc, linked / "new", BuildConfig()))
        self.assertFalse((self.source / "new").exists())

    def test_source_directory_stays_unchanged_during_build(self):
        before = {p.name: p.read_bytes() for p in self.source.iterdir()}
        with patch("socket.socket", side_effect=AssertionError("no socket expected")):
            self.build(("vtt_webp", "print_letter", "uvtt_slim", "custom"),
                       max_bytes=5000, include_index=True, create_zip=True)
        after = {p.name: p.read_bytes() for p in self.source.iterdir()}
        self.assertEqual(before, after)

    def test_batch_limits_charged_on_paired_rasters(self):
        (self.source / "Jetty_alt.png").write_bytes(picture())
        for key, value, code in (
            ("MAX_BATCH_PIXELS", 39500, "ERR_IMAGE_TOO_LARGE"),
            ("MAX_BATCH_BYTES", self.doc.stat().st_size + 2, "ERR_INPUT_TOO_LARGE"),
            ("MAX_FILES", 1, "ERR_INPUT_TOO_LARGE"),
        ):
            with self.subTest(limit=key), patch.object(limits, key, value):
                self.rejects(code, self.build)
                self.no_output()

    def test_print_and_artifact_limits(self):
        with patch("vttpack.pipeline.MAX_BATCH_TILES", 1):
            self.rejects("ERR_PRINT_PAGE_LIMIT", lambda: self.build(("print_letter", "print_a4")), 3)
        with patch("vttpack.pipeline.MAX_OUTPUT_BYTES", 100):
            self.rejects("ERR_OUTPUT_TOO_LARGE", self.build, 3)
        self.no_output()

    def test_single_file_reserved_name_and_renaming(self):
        self.rejects("ERR_UNSAFE_PATH", lambda: self.build(source=self.doc, map_name_override="CON"))
        self.rejects("ERR_INVALID_ARGS", lambda: self.build(map_name_override="Other"))
        m = self.build(source=self.doc, map_name_override="Café")
        self.assertEqual(m["artifacts"][0]["rel_path"], "uvtt_slim/Cafe.dd2vtt")

    def test_json_depth_and_escaped_delimiters(self):
        field = '{"commas": ",,,,,", "note": "a \\" }\\\" b"}'
        raw = json.dumps({"note": field, "dash": "—"}).encode()
        self.assertEqual(read_json(raw)["note"], field)
        with patch("vttpack.jsonio.MAX_JSON_DEPTH", 2):
            self.rejects("ERR_INVALID_JSON", self.build)

    def test_only_still_png_jpeg_webp(self):
        path = self.source / "Tile.png"
        path.write_bytes(picture(fmt="BMP"))
        self.rejects("ERR_INVALID_IMAGE_PAYLOAD", lambda: inspect_path(path))
        Image.new("RGB", (32, 32), "orange").save(
            path, format="PNG", save_all=True, append_images=[Image.new("RGB", (32, 32), "blue")]
        )
        self.rejects("ERR_INVALID_IMAGE_PAYLOAD", lambda: inspect_path(path))

    def test_mismatch_is_inspection_only(self):
        data = sample()
        data["resolution"]["map_size"]["x"] = 3
        self.doc.write_text(json.dumps(data))
        cfg = BuildConfig(allow_dimension_mismatch=True)
        self.assertEqual(inspect_path(self.doc, cfg)["warning_count"], 1)
        self.rejects("ERR_GRID_DIMENSION_MISMATCH", self.build, 3)
        self.rejects("ERR_INVALID_ARGS", lambda: self.build(allow_dimension_mismatch=True))
        self.no_output()

    def test_targets_and_numeric_arguments(self):
        for options in ({"targets": ()}, {"targets": ("custom",)}, {"targets": ("vtt_webp", "vtt_webp")},
                        {"margin_in": float("nan")}, {"uvtt_max_bytes": -1},
                        {"uvtt_quality": 0}, {"webp_quality": 101}):
            with self.subTest(options=options):
                self.rejects("ERR_INVALID_ARGS", lambda: self.build(**options))

    def test_release_has_independently_auditable_payload(self):
        r = self.build(create_zip=True)
        name = r["release_zip"]["filename"]
        archive = self.out / name
        with zipfile.ZipFile(archive) as zip_file:
            self.assertIsNone(zip_file.testzip())
            self.assertEqual(sorted(zip_file.namelist()),
                             ["release.sha256", "release_manifest.csv", "release_manifest.json",
                              "uvtt_slim/Jetty.dd2vtt"])
            for item in zip_file.infolist():
                self.assertEqual(item.date_time, (2026, 1, 1, 0, 0, 0))
                self.assertEqual(zip_file.read(item), (self.out / item.filename).read_bytes())
        self.assertEqual(verify_release(self.out)["archive_checked"], name)
        bad_files = [archive, self.out / (name + ".sha256"), self.out / "release_manifest.json",
                     self.out / "release_manifest.csv", self.out / "release.sha256",
                     self.out / "uvtt_slim/Jetty.dd2vtt"]
        for path in bad_files:
            with self.subTest(name=path.name):
                old = path.read_bytes()
                path.write_bytes(b"changed")
                self.rejects("ERR_VERIFY", lambda: verify_release(self.out), 3)
                path.write_bytes(old)
        self.assertEqual(verify_release(self.out)["status"], "PASS")

    def test_archive_omitted_or_missing_one_member(self):
        r = self.build(create_zip=True)
        archive = self.out / r["release_zip"]["filename"]
        archive.rename(self.home / "transport.zip")
        self.rejects("ERR_VERIFY", lambda: verify_release(self.out), 3)
        (self.out / (archive.name + ".sha256")).rename(self.home / "transport.sha256")
        self.assertIsNone(verify_release(self.out)["archive_checked"])

    def test_standalone_raster_jpeg_grid_and_custom_target(self):
        source = self.source / "Garden_2x1.jpg"
        source.write_bytes(picture(fmt="JPEG"))
        r = self.build(("custom",), source, max_bytes=2000)
        self.assertEqual(r["artifacts"][0]["final_ppi"], 140.0)
        self.assertEqual(verify_release(self.out)["artifact_count"], 1)

    def test_marketplace_downscale_and_strict_guard(self):
        # Color bands are deterministic and much smaller after resampling.
        src = self.source / "Stripe_4x3_140ppi.png"
        img = Image.new("RGB", (560, 420))
        img.putdata([(x % 9 * 29, y % 7 * 37, (x + y) % 12 * 23)
                     for y in range(420) for x in range(560)])
        img.save(src)
        with patch.dict("vttpack.pipeline.ROLL20_PROFILES", {"roll20_marketplace": 30000}):
            self.rejects("ERR_STRICT_WARNINGS", lambda: self.build(("roll20_marketplace",), src,
                         allow_downscale=True, strict=True), 3)
            self.no_output()
            a = self.build(("roll20_marketplace",), src, allow_downscale=True,
                           roll20_webp=True)["artifacts"][0]
        self.assertTrue(a["downscaled"])
        self.assertEqual((a["width_px"], a["height_px"], a["final_ppi"]), (280, 210, 70.0))
        self.assertEqual(a["format"], "JPEG")
        self.assertLessEqual(a["byte_size"], 30000)


class CliTests(Case):
    def test_module_and_console_contracts(self):
        def call(*args):
            return subprocess.run([sys.executable, "-B", "-m", "vttpack", *map(str, args)],
                                  capture_output=True, text=True, cwd=ROOT, check=False)

        self.assertIn("vttpack 1.1.0rc1", call("--version").stdout)
        self.assertEqual(call("inspect", self.source).returncode, 0)
        result = call("build", self.source, "--out", self.out, "--strict", "--json-log", "--zip")
        self.assertEqual(result.returncode, 0, result.stderr)
        doc = json.loads(result.stdout)
        self.assertEqual(doc["artifact_count"], 5)
        check = call("verify", self.out)
        self.assertEqual(check.returncode, 0, check.stderr)
        self.assertEqual(json.loads(check.stdout)["status"], "PASS")
        for path in (self.out / "release.sha256").read_text().splitlines():
            digest, rel = path.split("  ")
            self.assertEqual(hashlib.sha256((self.out / rel).read_bytes()).hexdigest(), digest)
        collision = call("build", self.source, "--out", self.out, "--json-log")
        self.assertEqual((collision.returncode, json.loads(collision.stderr)["error_code"]),
                         (2, "ERR_OUTPUT_CONFLICT"))

    def test_argument_validation_paths(self):
        with contextlib.redirect_stderr(io.StringIO()) as log:
            status = main(["build", str(self.source), "--out", str(self.out),
                           "--json-log", "--uvtt-max-bytes", "-1"])
        self.assertEqual(status, 2)
        self.assertEqual(json.loads(log.getvalue())["error_code"], "ERR_INVALID_ARGS")
        self.no_output()
