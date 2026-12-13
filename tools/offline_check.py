"""Rebuild the local wheel and test its CLI in a disposable, no-index environment.

Linux; requires the existing Python tools named in docs/verification.md. No
dependency downloads. Only the project wheel is staged into a temporary venv.
"""
from __future__ import annotations

import hashlib
from importlib import metadata
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import venv
import zipfile

ROOT = Path(__file__).resolve().parents[1]
OPTIONS = ["--include-index", "--strict", "--zip", "--uvtt-image-format", "PNG", "--max-bytes",
           "120000", "--exact-quality-scan"]


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def run():
    env = dict(os.environ, PIP_NO_INDEX="1", PIP_DISABLE_PIP_VERSION_CHECK="1",
               PIP_NO_CACHE_DIR="1", PIP_CONFIG_FILE=os.devnull,
               PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1", SOURCE_DATE_EPOCH="1797120000")
    for key in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "PIP_TARGET", "PIP_PREFIX", "PIP_USER",
                "PIP_FIND_LINKS", "PIP_EXTRA_INDEX_URL", "PIP_INDEX_URL"):
        env.pop(key, None)
    print(f"{platform.system()} {platform.machine()}; {platform.python_implementation()} {platform.python_version()}")
    print("; ".join(f"{p} {metadata.version(p)}" for p in ("pip", "setuptools", "Pillow")))
    with tempfile.TemporaryDirectory(prefix="vttpack-check-") as tmp:
        work = Path(tmp).resolve()
        env["TMPDIR"] = str(work)
        env["XDG_CACHE_HOME"] = str(work / "cache")

        def command(*args, expected=0):
            actual = subprocess.run(args, cwd=work, env=env, capture_output=True, text=True)
            if actual.returncode != expected:
                print(actual.stdout, actual.stderr)
                raise RuntimeError(f"{Path(args[0]).name} exited {actual.returncode}, expected {expected}")
            return actual

        src = work / "source"
        src.mkdir()
        for name in ["pyproject.toml", "LICENSE.txt", "README.md", "NOTICE.md"]:
            shutil.copyfile(ROOT / name, src / name)
        shutil.copytree(ROOT / "vttpack", src / "vttpack", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(ROOT / "tests", work / "tests", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(ROOT / "examples" / "maps", work / "maps")
        pip = [sys.executable, "-I", "-m", "pip", "--isolated", "--disable-pip-version-check", "--no-cache-dir"]
        print("Wheel: --no-index --no-deps --no-build-isolation; package source copied without parent checkout")
        command(*pip, "wheel", "--no-index", "--no-deps", "--no-build-isolation", "./source")
        wheel, = work.glob("*.whl")
        with zipfile.ZipFile(wheel) as z:
            check(z.testzip() is None, "Bad wheel CRC.")
            check(all(name.startswith(("vttpack/", wheel.name.split("-py")[0] + ".dist-info/"))
                      for name in z.namelist()), "Unrecognized wheel entry.")
            info = next(name for name in z.namelist() if name.endswith("/METADATA"))
            parsed = z.read(info).decode()
            for line in parsed.splitlines():
                if line.startswith(("Requires-Dist:", "License-Expression:", "Requires-Python:")):
                    print(line)
            check(all(any(n.endswith("/licenses/" + name) for n in z.namelist())
                      for name in ("LICENSE.txt", "NOTICE.md")), "Missing license files.")
        print(wheel.name, hashlib.sha256(wheel.read_bytes()).hexdigest())

        # Isolate third-party packages. The only links are the already
        # installed Pillow package, local codec directory and its metadata.
        target = work / "venv"
        venv.EnvBuilder(with_pip=False, system_site_packages=False, symlinks=True).create(target)
        python = target / "bin" / "python"
        cli = target / "bin" / "vttpack"
        site = Path(command(python, "-I", "-c", "import sysconfig; print(sysconfig.get_path('purelib'))").stdout.strip())
        pillow = metadata.distribution("Pillow")
        for name in sorted({str(f).split("/")[0] for f in pillow.files or []}):
            if name in ("PIL", "pillow.libs") or (name.lower().startswith("pillow-") and name.endswith(".dist-info")):
                (site / name).symlink_to(pillow.locate_file(name), target_is_directory=True)
        command(*pip, "--python", python, "install", "--no-index", "--no-deps", "--no-compile", wheel)
        probe = command(python, "-I", "-B", "-c",
                        "from importlib.metadata import distributions; "
                        "import vttpack, pathlib, sys; "
                        "print(pathlib.Path(vttpack.__file__).is_relative_to(sys.prefix)); "
                        "print(' '.join(sorted(d.name.lower() for d in distributions())))")
        check(probe.stdout.splitlines() == ["True", "pillow vttpack"], "Unexpected environment contents.")
        print("Isolated wheel import: PASS; only Pillow (local reference) and vttpack (local wheel).")
        print(command(cli, "--version").stdout.strip())
        tests = command(python, "-B", "-m", "unittest", "discover", "-v", "-s", "tests")
        print(tests.stderr.strip())
        inspect = json.loads(command(cli, "inspect", "maps", "--strict").stdout)
        check(inspect["maps"][0]["geometry"]["total_valid_wall_segments"] == 14, "Bad geometry.")
        print("Console inspect: PASS; 14 valid wall/object/portal segments.")
        first = None
        for prefix, out in (([cli], "a"), ([python, "-I", "-B", "-m", "vttpack"], "b")):
            report = json.loads(command(*prefix, "build", "maps", "--out", out, *OPTIONS, "--json-log").stdout)
            check(report["artifact_count"] == 10 and report["status"] == "PASS", "Unexpected build status.")
            digest = report["release_zip"]["sha256"]
            print(f"Build {out}: 10 artifacts, {report['warning_count']} warnings; ZIP SHA-256 {digest}")
            result = json.loads(command(*prefix, "verify", out).stdout)
            print(json.dumps(result, sort_keys=True))
            check(result["status"] == "PASS" and result["archive_checked"], "Bad verification.")
            if first is not None:
                check(digest == first, "Console/module output mismatch.")
            first = digest
        refusal = command(cli, "build", "maps", "--out", "a", "--json-log", expected=2)
        check(json.loads(refusal.stderr)["error_code"] == "ERR_OUTPUT_CONFLICT", "Did not refuse existing output.")
        command(cli, "verify", "a")
        print("No-overwrite retry: exit 2, ERR_OUTPUT_CONFLICT; original release reverified.")
        command(*pip, "--python", python, "uninstall", "-y", "vttpack")
        check(not cli.exists(), "Uninstall left CLI entry point.")
        command(python, "-I", "-c", "import importlib.util; raise SystemExit(importlib.util.find_spec('vttpack') is not None)")
        print("Temporary project uninstall: PASS.")
    print("Offline clean-install check: PASS.")


if __name__ == "__main__":
    run()
