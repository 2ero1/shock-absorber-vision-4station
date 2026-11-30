from __future__ import annotations

import logging
import multiprocessing as mp
import queue
from datetime import date
from pathlib import Path
from typing import Any

from .config import load_runtime_config, resolve_release_path
from .communication.plc_server import plc_server_worker
from .observability.runtime_health import (
    EventLogWriter,
    clear_today_service_log,
    prune_dated_directories,
)
from .workers import station1_worker, station2_worker


class InspectionController:
    def __init__(
        self,
        config_path: Path | str,
        station1_commands: Any | None = None,
        station2_commands: Any | None = None,
        event_queue: Any | None = None,
    ) -> None:
        self.config_path = str(Path(config_path).resolve())
        self._context = mp.get_context("spawn")
        self.station1_commands = station1_commands or self._context.Queue(maxsize=8)
        self.station2_commands = station2_commands or self._context.Queue(maxsize=8)
        self.event_queue = event_queue or self._context.Queue(maxsize=100)
        config = load_runtime_config(self.config_path)
        self._config = config
        self._event_log = EventLogWriter(
            resolve_release_path(Path(self.config_path), config.logging.directory)
        )
        if config.plc.enabled:
            self.plc_result_queue = self._context.Queue(
                maxsize=config.plc.queue_maxsize
            )
            self.plc_commands = self._context.Queue(maxsize=8)
        else:
            self.plc_result_queue = None
            self.plc_commands = None
        self.station1_process: mp.Process | None = None
        self.station2_process: mp.Process | None = None
        self.plc_process: mp.Process | None = None
        self._owned_station1_process: mp.Process | None = None
        self._owned_station2_process: mp.Process | None = None
        self._owned_plc_process: mp.Process | None = None

    def start(self) -> None:
        if (
            self._owned_station1_process is not None
            and self._owned_station1_process.is_alive()
        ):
            return
        if self._config.plc.enabled and self._owned_plc_process is not None:
            self.plc_result_queue = self._context.Queue(
                maxsize=self._config.plc.queue_maxsize
            )
            self.plc_commands = self._context.Queue(maxsize=8)
        # A stop command belongs to one process generation. Never reuse a
        # station queue after stopping; otherwise the next worker can consume
        # the previous generation's stop command and exit immediately.
        if self._owned_station1_process is not None or self._owned_station2_process is not None:
            self.station1_commands = self._context.Queue(maxsize=8)
            self.station2_commands = self._context.Queue(maxsize=8)
        for station in ("station1", "station2"):
            prune_dated_directories(
                self._config.output_root / station / "debug",
                self._config.debug.retention_days,
                today=date.today(),
            )
        self.station1_process = self._context.Process(
            target=station1_worker,
            args=(
                self.station1_commands,
                self.event_queue,
                self.config_path,
                self.plc_result_queue,
            ),
            name="tongxun-station1",
        )
        self.station2_process = self._context.Process(
            target=station2_worker,
            args=(
                self.station2_commands,
                self.event_queue,
                self.config_path,
                self.plc_result_queue,
            ),
            name="tongxun-station2",
        )
        self._owned_station1_process = self.station1_process
        self._owned_station2_process = self.station2_process
        if self.plc_result_queue is not None and self.plc_commands is not None:
            self.plc_process = self._context.Process(
                target=plc_server_worker,
                args=(
                    self.plc_result_queue,
                    self.plc_commands,
                    self.event_queue,
                    self.station1_commands,
                    self.station2_commands,
                    self.config_path,
                ),
                name="tongxun-plc",
            )
            self._owned_plc_process = self.plc_process
        self.station1_process.start()
        self.station2_process.start()
        if self._owned_plc_process is not None:
            self._owned_plc_process.start()

    def stop(self, timeout: float = 5.0) -> None:
        for commands in (self.station1_commands, self.station2_commands):
            commands.put({"type": "stop"})
        for process in (
            self._owned_station1_process,
            self._owned_station2_process,
        ):
            if process is None:
                continue
            process.join(timeout)
            if process.is_alive():
                process.terminate()
                process.join(1.0)
        if self.plc_commands is not None:
            self.plc_commands.put({"type": "stop"})
        process = self._owned_plc_process
        if process is not None:
            process.join(min(max(timeout, 0.0), 5.0))
            if process.is_alive():
                process.terminate()
                process.join(1.0)

    def trigger_station1(self, algorithm: str = "config1") -> None:
        self.station1_commands.put(
            {"type": "trigger", "source": "ui", "algorithm": algorithm}
        )

    def trigger_station2(self, algorithm: str = "config1") -> None:
        self.station2_commands.put(
            {"type": "trigger", "source": "ui", "algorithm": algorithm}
        )

    def emit_event(self, event: dict[str, Any]) -> None:
        """将服务层事件交给统一事件泵，确保也会落入事件日志。"""
        self.event_queue.put(dict(event))

    def reconnect_station1(self) -> None:
        self.station1_commands.put({"type": "reconnect"})

    def clear_operator_and_service_logs(self) -> list[str]:
        operator_path = self._event_log.clear_today_operator_log()
        service_path = clear_today_service_log(
            operator_path.parent,
            handlers=list(logging.getLogger().handlers),
        )
        return [operator_path.name, service_path.name]

    def set_product_algorithm(self, value: str) -> None:
        if value not in {"config1", "config2"}:
            raise ValueError("两工位产品类型只允许config1或config2")
        self.station1_commands.put({"type": "set_algorithm", "value": value})
        self.station2_commands.put({"type": "set_algorithm", "value": value})

    def reload_config(self) -> None:
        self.station1_commands.put({"type": "reload_config"})
        self.station2_commands.put({"type": "reload_config"})

    def poll_events(self) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        try:
            while True:
                event = self.event_queue.get_nowait()
                self._event_log.write(event)
                events.append(event)
        except queue.Empty:
            return events
