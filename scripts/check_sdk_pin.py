#!/usr/bin/env python3
"""Verify manifest.json, pyproject.toml, and uv.lock pin the same herohealth version."""

from __future__ import annotations

import argparse
import json
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXACT_PIN_RE = re.compile(r"^herohealth==([0-9]+\.[0-9]+\.[0-9]+)$")


def verify_sdk_pin(
    root: Path = ROOT,
    *,
    skip_lock_check: bool = False,
) -> str:
    """Return the verified exact ``herohealth`` version or raise ``ValueError``."""
    manifest_path = root / "custom_components" / "hero_health" / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    requirements = manifest.get("requirements")
    if not isinstance(requirements, list):
        raise ValueError("manifest.json must declare a list of requirements")
    hero_reqs = [
        req
        for req in requirements
        if isinstance(req, str) and req.strip().lower().startswith("herohealth")
    ]
    if len(hero_reqs) != 1:
        raise ValueError(
            "manifest.json must declare exactly one herohealth requirement"
        )
    match = EXACT_PIN_RE.match(hero_reqs[0].strip())
    if not match:
        raise ValueError(
            "manifest.json herohealth requirement must be an exact == pin: "
            f"{hero_reqs[0]!r}"
        )
    manifest_version = match.group(1)

    pyproject_path = root / "pyproject.toml"
    pyproject = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    deps = pyproject.get("project", {}).get("dependencies", [])
    py_hero_reqs = [
        dep
        for dep in deps
        if isinstance(dep, str) and dep.strip().lower().startswith("herohealth")
    ]
    if (
        len(py_hero_reqs) != 1
        or py_hero_reqs[0].strip() != f"herohealth=={manifest_version}"
    ):
        raise ValueError(
            f"pyproject.toml dependencies must pin herohealth=={manifest_version}"
        )

    uv_sources = pyproject.get("tool", {}).get("uv", {}).get("sources", {})
    if isinstance(uv_sources, dict) and "herohealth" in uv_sources:
        raise ValueError("tool.uv.sources must not override herohealth")

    if not skip_lock_check:
        lock_path = root / "uv.lock"
        if not lock_path.is_file():
            raise ValueError("uv.lock is missing")
        lock = tomllib.loads(lock_path.read_text(encoding="utf-8"))
        packages = [
            pkg
            for pkg in lock.get("package", [])
            if isinstance(pkg, dict) and pkg.get("name") == "herohealth"
        ]
        if len(packages) != 1:
            raise ValueError("uv.lock must contain exactly one herohealth package")
        pkg = packages[0]
        if pkg.get("version") != manifest_version:
            raise ValueError(
                f"uv.lock herohealth version {pkg.get('version')!r} "
                f"!= {manifest_version!r}"
            )
        source = pkg.get("source", {})
        if not isinstance(source, dict) or not source.get("registry"):
            raise ValueError("uv.lock herohealth source must be a PyPI registry")

    return manifest_version


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--skip-lock-check",
        action="store_true",
        help="Skip uv.lock verification (for local pre-publication SDK testing only)",
    )
    args = parser.parse_args(argv)
    version = verify_sdk_pin(skip_lock_check=args.skip_lock_check)
    print(f"Verified herohealth=={version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
