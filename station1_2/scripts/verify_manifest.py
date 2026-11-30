from __future__ import annotations

import argparse
import hashlib
import re
from pathlib import Path, PurePosixPath


MANIFEST_NAME = "MANIFEST.sha256"
MANIFEST_LINE = re.compile(r"^([0-9a-fA-F]{64})  (.+)$")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_relative_path(value: str) -> str | None:
    path = PurePosixPath(value)
    if path.is_absolute() or value != path.as_posix():
        return None
    if not path.parts or any(part in {"", ".", ".."} for part in path.parts):
        return None
    if path.parts[0].endswith(":") or value == MANIFEST_NAME:
        return None
    return path.as_posix()


def _read_manifest(manifest_path: Path) -> tuple[dict[str, str], list[str]]:
    entries: dict[str, str] = {}
    errors: list[str] = []
    for line_number, line in enumerate(
        manifest_path.read_text(encoding="utf-8-sig").splitlines(), start=1
    ):
        match = MANIFEST_LINE.fullmatch(line)
        if match is None:
            errors.append(f"invalid manifest line {line_number}")
            continue
        digest, raw_path = match.groups()
        relative_path = _safe_relative_path(raw_path)
        if relative_path is None:
            errors.append(f"invalid manifest path at line {line_number}: {raw_path}")
            continue
        if relative_path in entries:
            errors.append(f"duplicate manifest path: {relative_path}")
            continue
        entries[relative_path] = digest.lower()
    return entries, errors


def verify_manifest(release_root: Path) -> list[str]:
    release_root = Path(release_root).resolve()
    manifest_path = release_root / MANIFEST_NAME
    if not manifest_path.is_file():
        return [f"missing: {MANIFEST_NAME}"]

    expected, errors = _read_manifest(manifest_path)
    actual = {
        path.relative_to(release_root).as_posix(): path
        for path in release_root.rglob("*")
        if path.is_file() and path != manifest_path
    }

    comparisons: list[tuple[str, str]] = []
    for relative_path in sorted(set(expected) | set(actual)):
        if relative_path not in expected:
            comparisons.append((relative_path, f"extra: {relative_path}"))
        elif relative_path not in actual:
            comparisons.append((relative_path, f"missing: {relative_path}"))
        elif _sha256(actual[relative_path]) != expected[relative_path]:
            comparisons.append((relative_path, f"modified: {relative_path}"))

    errors.extend(message for _, message in comparisons)
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify a release SHA-256 manifest.")
    parser.add_argument("release_root", type=Path)
    args = parser.parse_args()

    errors = verify_manifest(args.release_root)
    if errors:
        for error in errors:
            print(error)
        return 1
    print(f"Manifest verified: {args.release_root}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
