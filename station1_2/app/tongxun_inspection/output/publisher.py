from __future__ import annotations

import os
import shutil
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, UnidentifiedImageError

from ..models import AlgorithmOutcome, InspectionTask


IMAGE_SUFFIXES = {".bmp", ".jpg", ".jpeg", ".png", ".tif", ".tiff"}
FALLBACK_CANVAS_SIZE = (1280, 720)


def _atomic_copy(source: Path, destination: Path) -> None:
    temp = destination.with_suffix(destination.suffix + ".tmp")
    with source.open("rb") as input_handle, temp.open("wb") as output_handle:
        shutil.copyfileobj(input_handle, output_handle)
        output_handle.flush()
        os.fsync(output_handle.fileno())
    os.replace(temp, destination)


def _atomic_save_jpeg(image: Image.Image, destination: Path) -> None:
    temp = destination.with_suffix(destination.suffix + ".tmp")
    with temp.open("wb") as handle:
        image.save(handle, format="JPEG", quality=95)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp, destination)


def _render_fallback_debug(source: Path, destination: Path, title: str, detail: str) -> None:
    try:
        with Image.open(source) as loaded:
            image = loaded.convert("RGB")
    except (FileNotFoundError, OSError, UnidentifiedImageError):
        image = Image.new("RGB", FALLBACK_CANVAS_SIZE, (36, 40, 46))

    # A missing algorithm debug image must never hide the source image.  Match
    # the normal failure overlays: draw compact red diagnostics directly on
    # the frame and do not add a black banner or any opaque covering layer.
    banner = ImageDraw.Draw(image)
    font = ImageFont.load_default()
    lines = (title, detail)
    line_height = 14
    y = max(4, image.height - line_height * len(lines) - 6)
    for line in lines:
        banner.text((12, y), line, fill=(255, 0, 0), font=font)
        y += line_height
    _atomic_save_jpeg(image, destination)


def publish_debug(
    outcome: AlgorithmOutcome,
    task: InspectionTask,
    output_root: Path | str,
) -> Path:
    station_dir = "station1" if task.station == "S1" else "station2"
    date_dir = task.created_at.strftime("%Y-%m-%d")
    destination = Path(output_root) / station_dir / "debug" / date_dir / f"{task.task_id}_debug.jpg"
    destination.parent.mkdir(parents=True, exist_ok=True)

    source_debug = outcome.debug_path
    if source_debug is not None and source_debug.is_file():
        try:
            with Image.open(source_debug) as image:
                image.load()
            if source_debug.suffix.lower() in {".jpg", ".jpeg"}:
                _atomic_copy(source_debug, destination)
            else:
                with Image.open(source_debug) as image:
                    _atomic_save_jpeg(image.convert("RGB"), destination)
            return destination
        except (OSError, UnidentifiedImageError):
            detail = f"Algorithm debug could not be decoded: {source_debug.name}"
    elif source_debug is None:
        detail = "Algorithm did not provide a final debug image"
    else:
        detail = f"Algorithm debug file is missing: {source_debug.name}"

    error_detail = outcome.error.strip()
    if error_detail:
        detail = f"{detail}; {error_detail}"
    _render_fallback_debug(
        task.image_path,
        destination,
        f"Station {task.station}  Task {task.task_id}",
        detail,
    )
    return destination


def publish_intermediate_images(
    task_dir: Path | str,
    final_debug_path: Path | str | None,
    task: InspectionTask,
    output_root: Path | str,
) -> list[Path]:
    source_root = Path(task_dir)
    final_debug = Path(final_debug_path).resolve() if final_debug_path else None
    station_dir = "station1" if task.station == "S1" else "station2"
    destination_root = (
        Path(output_root)
        / station_dir
        / "intermediate"
        / task.created_at.strftime("%Y-%m-%d")
        / task.task_id
    )
    published: list[Path] = []
    for source in sorted(source_root.rglob("*")):
        if not source.is_file() or source.suffix.lower() not in IMAGE_SUFFIXES:
            continue
        if final_debug is not None and source.resolve() == final_debug:
            continue
        destination = destination_root / source.relative_to(source_root)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        published.append(destination)
    return published


def finalize_source(
    image_path: Path | str,
    success: bool,
    keep_source: bool,
    archive_dir: Path | str,
    error_dir: Path | str,
) -> Path | None:
    source = Path(image_path)
    if not source.exists():
        return None
    if not success:
        destination_dir = Path(error_dir)
    elif keep_source:
        destination_dir = Path(archive_dir)
    else:
        source.unlink()
        return None
    destination_dir.mkdir(parents=True, exist_ok=True)
    destination = destination_dir / source.name
    os.replace(source, destination)
    return destination
