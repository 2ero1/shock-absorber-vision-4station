from __future__ import annotations

import os
import time
from pathlib import Path

import cv2
import numpy as np

from ..tasking import create_task_id


IMAGE_EXTENSIONS = {".bmp", ".jpg", ".jpeg", ".png", ".tif", ".tiff"}


def wait_until_complete(path: Path, stable_checks: int, stable_interval: float) -> bool:
    if stable_checks <= 0:
        raise ValueError("stable_checks必须大于0")
    last_size = -1
    stable_count = 0
    for _ in range(stable_checks + 1):
        try:
            current_size = path.stat().st_size
        except FileNotFoundError:
            return False
        if current_size > 0 and current_size == last_size:
            stable_count += 1
            if stable_count >= stable_checks:
                return True
        else:
            stable_count = 0
        last_size = current_size
        if stable_interval > 0:
            time.sleep(stable_interval)
    return False


def image_decodes(path: Path) -> bool:
    try:
        data = np.fromfile(str(path), dtype=np.uint8)
    except OSError:
        return False
    return data.size > 0 and cv2.imdecode(data, cv2.IMREAD_UNCHANGED) is not None


def claim_file(path: Path, processing_dir: Path, task_id: str) -> Path:
    processing_dir.mkdir(parents=True, exist_ok=True)
    destination = processing_dir / f"{task_id}{path.suffix.lower()}"
    os.replace(path, destination)
    return destination


class FtpIntake:
    def __init__(
        self,
        incoming_dir: Path | str,
        processing_dir: Path | str,
        stable_checks: int = 3,
        stable_interval: float = 0.2,
    ) -> None:
        self.incoming_dir = Path(incoming_dir)
        self.processing_dir = Path(processing_dir)
        self.stable_checks = stable_checks
        self.stable_interval = stable_interval
        self.incoming_dir.mkdir(parents=True, exist_ok=True)
        self.processing_dir.mkdir(parents=True, exist_ok=True)

    def poll_once(self) -> list[Path]:
        claimed: list[Path] = []
        candidates = sorted(
            path
            for path in self.incoming_dir.iterdir()
            if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS
        )
        for path in candidates:
            if not wait_until_complete(path, self.stable_checks, self.stable_interval):
                continue
            if not image_decodes(path):
                continue
            task_id = create_task_id("S2")
            try:
                claimed.append(claim_file(path, self.processing_dir, task_id))
            except FileNotFoundError:
                continue
        return claimed

