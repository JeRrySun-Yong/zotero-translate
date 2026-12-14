#!/usr/bin/env python3
"""Build version-checked release assets (XPI, update.json, SHA256SUMS.txt).

Verifies that ``pyproject.toml`` and ``plugin/addon/manifest.json`` agree on
the release version (and match ``--expected-version`` when provided, e.g. from a
``v*`` git tag), packages ``plugin/dist/zotero-translate.xpi`` deterministically,
generates Zotero's ``update.json`` pointing at the GitHub Release asset URL, and
writes ``SHA256SUMS.txt``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import time
import zipfile
from pathlib import Path

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover - fallback for older system python3
    tomllib = None

DEFAULT_REPO_ROOT = Path(__file__).resolve().parent.parent
XPI_FILENAME = "zotero-translate.xpi"
UPDATE_FILENAME = "update.json"
CHECKSUMS_FILENAME = "SHA256SUMS.txt"


def _read_pyproject_version(pyproject_text: str) -> str:
    """Extract ``[project].version`` from ``pyproject.toml``."""
    if tomllib is not None:
        return str(tomllib.loads(pyproject_text)["project"]["version"]).strip()

    in_project = False
    for line in pyproject_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("["):
            in_project = stripped == "[project]"
            continue
        if in_project:
            match = re.match(r'^version\s*=\s*["\']([^"\']+)["\']', stripped)
            if match:
                return match.group(1).strip()
    raise ValueError("Could not find [project].version in pyproject.toml")


def load_versions(repo_root: Path) -> tuple[str, dict]:
    """Return ``(pyproject_version, addon_manifest)`` and assert both match."""
    pyproject_path = repo_root / "pyproject.toml"
    manifest_path = repo_root / "plugin" / "addon" / "manifest.json"

    pyproject_version = _read_pyproject_version(pyproject_path.read_text(encoding="utf-8"))

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest_version = str(manifest["version"]).strip()

    if pyproject_version != manifest_version:
        raise ValueError(
            f"Version mismatch: pyproject.toml has {pyproject_version!r}, "
            f"plugin/addon/manifest.json has {manifest_version!r}"
        )
    return pyproject_version, manifest


def _zip_timestamp() -> tuple[int, int, int, int, int, int]:
    """Return a deterministic UTC timestamp tuple for zip entries."""
    epoch = os.environ.get("SOURCE_DATE_EPOCH")
    if epoch:
        tm = time.gmtime(int(epoch))
        return (max(tm.tm_year, 1980), tm.tm_mon, tm.tm_mday, tm.tm_hour, tm.tm_min, tm.tm_sec)
    return (2024, 1, 1, 0, 0, 0)


def build_xpi(addon_dir: Path, xpi_path: Path) -> None:
    """Package ``addon_dir`` into a deterministic ``.xpi`` zip archive."""
    xpi_path.parent.mkdir(parents=True, exist_ok=True)
    stamp = _zip_timestamp()
    with zipfile.ZipFile(xpi_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for file_path in sorted(addon_dir.rglob("*")):
            if not file_path.is_file() or file_path.name == ".DS_Store":
                continue
            rel_posix = file_path.relative_to(addon_dir).as_posix()
            info = zipfile.ZipInfo(filename=rel_posix, date_time=stamp)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, file_path.read_bytes())


def sha256_file(path: Path) -> str:
    """Return lowercase hex SHA-256 digest of ``path``."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_update_manifest(
    manifest: dict,
    xpi_sha256: str,
    repository: str | None = None,
) -> dict:
    """Construct Zotero's ``update.json`` structure for the built XPI."""
    version = str(manifest["version"]).strip()
    zotero = manifest["applications"]["zotero"]
    repo_slug = (repository or os.environ.get("GITHUB_REPOSITORY") or "").strip()
    if repo_slug:
        base_url = f"https://github.com/{repo_slug}"
    else:
        base_url = str(manifest["homepage_url"]).rstrip("/")

    update_link = f"{base_url}/releases/download/v{version}/{XPI_FILENAME}"
    return {
        "addons": {
            zotero["id"]: {
                "updates": [
                    {
                        "version": version,
                        "update_link": update_link,
                        "update_hash": f"sha256:{xpi_sha256}",
                        "applications": {
                            "zotero": {
                                "strict_min_version": zotero["strict_min_version"],
                                "strict_max_version": zotero["strict_max_version"],
                            }
                        },
                    }
                ]
            }
        }
    }


def build_release_assets(
    repo_root: Path,
    output_dir: Path,
    expected_version: str | None = None,
    repository: str | None = None,
) -> dict[str, str]:
    """Build XPI, ``update.json``, and ``SHA256SUMS.txt`` into ``output_dir``."""
    version, manifest = load_versions(repo_root)
    if expected_version is not None:
        normalized = expected_version.removeprefix("v").strip()
        if normalized != version:
            raise ValueError(
                f"Tag/expected version {normalized!r} does not match project version {version!r}"
            )

    output_dir.mkdir(parents=True, exist_ok=True)
    xpi_path = output_dir / XPI_FILENAME
    update_path = output_dir / UPDATE_FILENAME
    checksums_path = output_dir / CHECKSUMS_FILENAME

    build_xpi(repo_root / "plugin" / "addon", xpi_path)
    xpi_hash = sha256_file(xpi_path)

    update_data = build_update_manifest(manifest, xpi_hash, repository=repository)
    update_path.write_text(json.dumps(update_data, indent=2) + "\n", encoding="utf-8")
    update_hash = sha256_file(update_path)

    checksums_text = (
        f"{xpi_hash}  {XPI_FILENAME}\n"
        f"{update_hash}  {UPDATE_FILENAME}\n"
    )
    checksums_path.write_text(checksums_text, encoding="utf-8")

    return {
        "version": version,
        "xpi": str(xpi_path),
        "update_json": str(update_path),
        "checksums": str(checksums_path),
        "xpi_sha256": xpi_hash,
        "update_link": update_data["addons"][manifest["applications"]["zotero"]["id"]]["updates"][0][
            "update_link"
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=DEFAULT_REPO_ROOT,
        help="Repository root containing pyproject.toml and plugin/addon.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Directory for built assets (default: <repo-root>/plugin/dist).",
    )
    parser.add_argument(
        "--expected-version",
        default=None,
        help="Expected release version or tag (e.g. 0.2.0 or v0.2.0).",
    )
    parser.add_argument(
        "--repository",
        default=None,
        help="GitHub owner/repo slug (defaults to GITHUB_REPOSITORY env var).",
    )
    args = parser.parse_args(argv)
    output_dir = args.output_dir or (args.repo_root / "plugin" / "dist")
    result = build_release_assets(
        repo_root=args.repo_root.resolve(),
        output_dir=output_dir.resolve(),
        expected_version=args.expected_version,
        repository=args.repository,
    )
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
