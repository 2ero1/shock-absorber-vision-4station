from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class InspectionTask:
    task_id: str
    station: str
    image_path: Path
    created_at: datetime
    algorithm: str | None = None


@dataclass(frozen=True)
class AlgorithmOutcome:
    ok: bool
    debug_path: Path | None
    result_count: int
    metadata: dict[str, Any] = field(default_factory=dict)
    error: str = ""

