from __future__ import annotations

from datetime import datetime
from itertools import count
from threading import Lock


_counter = count(1)
_counter_lock = Lock()


def create_task_id(station: str, now: datetime | None = None) -> str:
    normalized = station.strip().upper()
    if normalized not in {"S1", "S2"}:
        raise ValueError("station只允许S1或S2")
    timestamp = now or datetime.now()
    with _counter_lock:
        sequence = next(_counter)
    return f"{normalized}_{timestamp:%Y%m%d_%H%M%S}_{timestamp.microsecond // 1000:03d}_{sequence:06d}"

