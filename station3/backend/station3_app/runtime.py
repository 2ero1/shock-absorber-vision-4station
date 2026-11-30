from __future__ import annotations

import json
import shutil
import stat
import threading
import time
from datetime import datetime
from dataclasses import dataclass
from pathlib import Path
from queue import Empty, Queue
from typing import Any, Callable

from .config import Station3Config, load_config
from .pipeline import Station3Algorithm
from .communication.modbus import (
    ModbusBlock,
    ModbusError,
    ModbusRequestContext,
    RESULT_NG,
    RESULT_NONE,
    angle_word,
    NO_ANGLE,
)


IMAGE_EXTENSIONS = {".bmp", ".jpg", ".jpeg", ".png", ".tif", ".tiff"}


@dataclass(frozen=True)
class InspectionRequest:
    request_id: int
    recipe: int
    explicit_source: Path | None
    trigger_source: str
    modbus: ModbusRequestContext | None = None


class Station3Runtime:
    """工位3运行时：输入、算法、落盘和状态通知。"""

    def __init__(self, config_path: Path | str, event_callback: Callable[[dict[str, Any]], None] | None = None) -> None:
        self.config_path = Path(config_path).resolve()
        self.config: Station3Config = load_config(self.config_path)
        self.event_callback = event_callback
        self._events: Queue[dict[str, Any]] = Queue()
        self._requests: Queue[InspectionRequest] = Queue()
        self._stop = threading.Event()
        self._worker: threading.Thread | None = None
        self._state_lock = threading.RLock()
        self._state = "STOPPED"
        self._request_id = 0
        self._replay_index = 0
        self._algorithm: Station3Algorithm | None = None
        self._camera: Any | None = None
        self._replay_images: list[Path] = []
        self._plc: ModbusBlock | None = None
        self._recipe = self.config.plc.default_recipe

    @property
    def state(self) -> str:
        with self._state_lock:
            return self._state

    def _set_state(self, state: str) -> None:
        with self._state_lock:
            self._state = state
        self._emit({"type": "state", "state": state})

    def _emit(self, event: dict[str, Any]) -> None:
        event.setdefault("created_at", datetime.now().astimezone().isoformat(timespec="seconds"))
        self._events.put(event)
        if self.event_callback:
            try:
                self.event_callback(event)
            except Exception:
                pass

    def poll(self, timeout: float = 0.0) -> dict[str, Any] | None:
        try:
            return self._events.get(timeout=timeout)
        except Empty:
            return None

    def start(self) -> None:
        if self.state not in {"STOPPED", "ERROR"}:
            return
        self._set_state("STARTING")
        try:
            self.config = load_config(self.config_path)
            self._recipe = self.config.plc.default_recipe
            self._requests = Queue()
            self.config.output_dir.mkdir(parents=True, exist_ok=True)
            self._cleanup_expired_data()
            if not self.config.model.model_path.is_file():
                raise FileNotFoundError(f"模型文件不存在: {self.config.model.model_path}")
            if not self.config.model.script_path.is_file():
                raise FileNotFoundError(f"算法脚本不存在: {self.config.model.script_path}")
            self._emit({"type": "startup_phase", "phase": "algorithm_init", "status": "starting"})
            self._algorithm = Station3Algorithm(self.config)
            self._emit({"type": "startup_phase", "phase": "algorithm_init", "status": "ready"})
            if self.config.source_mode == "folder":
                self._replay_images = sorted(
                    p for p in self.config.replay_dir.iterdir()
                    if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS
                ) if self.config.replay_dir.is_dir() else []
                if not self._replay_images:
                    raise FileNotFoundError(f"回放目录没有图片: {self.config.replay_dir}")
            else:
                self._connect_camera()
            self._stop.clear()
            if self.config.plc.enabled:
                self._plc = ModbusBlock(self.config.plc, self.select_recipe, event_callback=self._on_modbus_event)
                try:
                    self._plc.start()
                except RuntimeError as exc:
                    cause = exc.__cause__
                    code = getattr(cause, "winerror", None) or getattr(cause, "errno", None)
                    if self.config.source_mode != "folder" or code not in (10049, 99):
                        raise
                    self._plc = None
                    self._emit({"type": "warning", "message": "离线回放：现场IP不可用，Modbus未启动；可继续进行图片检测。"})
                if self._plc is not None:
                    self._emit({"type": "info", "message": f"Modbus已监听 {self._plc.endpoint[0]}:{self._plc.endpoint[1]}，配方地址={self.config.plc.recipe_address}，结果地址={self.config.plc.result_address}，角度地址={self.config.plc.angle_address}"})
            self._worker = threading.Thread(target=self._worker_loop, name="station3-worker", daemon=True)
            self._worker.start()
            self._set_state("READY")
            self._emit({"type": "recipe", "recipe": self._recipe, "message": f"当前配方Top{self._recipe}"})
            self._emit({"type": "info", "message": f"工位3已就绪，输入模式={self.config.source_mode}"})
        except Exception as exc:
            if self._plc is not None:
                self._plc.stop()
                self._plc = None
            self._release_input()
            self._set_state("ERROR")
            self._emit({"type": "error", "message": str(exc)})
            raise

    def _connect_camera(self) -> None:
        if not self.config.camera.enabled:
            raise RuntimeError("MVS模式要求camera.enabled=true")
        if not self.config.camera.serial.strip():
            raise RuntimeError("MVS模式要求填写相机序列号")
        from .acquisition.mvs_camera import MvsCamera
        from .acquisition.mvs_camera import find_mvs_import_dir, find_mvs_runtime_dir
        mvs_dir = find_mvs_import_dir(self.config.camera.mvs_import_dir)
        if mvs_dir is None:
            raise RuntimeError("未找到MVS Python接口目录，请安装MVS或在设置中指定MvImport")
        runtime_dir = find_mvs_runtime_dir(mvs_dir)
        if runtime_dir is None:
            raise RuntimeError("未找到MVS原生运行库MvCameraControl.dll，请确认已安装MVS x64运行库")
        self._emit({"type": "startup_phase", "phase": "mvs_init", "status": "starting", "python_dir": str(mvs_dir), "runtime_dir": str(runtime_dir)})
        self._camera = MvsCamera(mvs_import_dir=mvs_dir)
        device = self._camera.connect(
            self.config.camera.serial,
            trigger_source=self.config.camera.trigger_source,
            exposure_time_us=self.config.camera.exposure_time_us,
            gain=(self.config.camera.top1_gain if self._recipe == 1 else self.config.camera.top2_gain),
        )
        self._emit({"type": "startup_phase", "phase": "mvs_init", "status": "ready"})
        self._emit({"type": "info", "message": f"相机已连接：{device.model} / {device.serial}"})

    def trigger(self, source_path: Path | str | None = None) -> bool:
        with self._state_lock:
            return self._trigger_locked(source_path, trigger_source="manual")

    def _trigger_locked(
        self,
        source_path: Path | str | None = None,
        *,
        trigger_source: str,
        modbus: ModbusRequestContext | None = None,
    ) -> bool:
        if self._state != "READY":
            self._emit({"type": "warning", "message": f"当前状态{self._state}不可触发"})
            return False
        explicit_source = Path(source_path).resolve() if source_path is not None else None
        if explicit_source is not None:
            if self.config.source_mode != "folder":
                raise ValueError("显式图片路径只用于folder离线回放")
            if not explicit_source.is_file() or explicit_source.suffix.lower() not in IMAGE_EXTENSIONS:
                raise FileNotFoundError(f"离线图片不存在或格式不支持: {explicit_source}")
        self._request_id += 1
        self._set_state("PROCESSING")
        if self._plc is not None:
            self._plc.clear_result()
        request = InspectionRequest(
            request_id=self._request_id,
            recipe=self._recipe,
            explicit_source=explicit_source,
            trigger_source=trigger_source,
            modbus=modbus,
        )
        self._record_event({
            "type": "phase",
            "phase": "request_accepted",
            "request_id": request.request_id,
            "recipe": f"top{request.recipe}",
            "trigger_source": request.trigger_source,
            "modbus": self._modbus_event(request.modbus),
        })
        self._requests.put(request)
        return True

    def trigger_recipe(self, recipe: int) -> bool:
        """Select a recipe and enqueue exactly one operator soft trigger."""
        with self._state_lock:
            if self._state != "READY":
                self._emit({"type": "warning", "message": f"当前状态{self._state}不可触发"})
                return False
            if recipe not in (1, 2):
                raise ModbusError(3, "配方只能是1或2")
            if self._recipe != recipe:
                self._recipe = recipe
                if self._plc is not None:
                    self._plc.clear_result()
            self._emit({"type": "recipe", "recipe": recipe, "message": f"已切换到Top{recipe}配方"})
            return self._trigger_locked(None, trigger_source="manual_recipe")

    def select_recipe(
        self,
        recipe: int,
        modbus: ModbusRequestContext | None = None,
        *,
        trigger_on_write: bool | None = None,
    ) -> None:
        with self._state_lock:
            if self._state != "READY":
                raise ModbusError(6, "工位未就绪或处理中，请稍后再写")
            if recipe not in (1, 2):
                raise ModbusError(3, "配方只能是1或2")
            if self._recipe != recipe:
                self._recipe = recipe
                if self._plc is not None:
                    self._plc.clear_result()
            self._emit({"type": "recipe", "recipe": recipe, "message": f"已切换到Top{recipe}配方"})
            should_trigger = self.config.plc.trigger_on_write if trigger_on_write is None else trigger_on_write
            if should_trigger:
                self._trigger_locked(None, trigger_source="modbus", modbus=modbus)

    def stop(self) -> None:
        with self._state_lock:
            self._stop.set()
            self._set_state("STOPPING")
        if self._plc is not None:
            self._plc.stop()
            self._plc = None
        if self._worker and self._worker.is_alive():
            self._worker.join(timeout=2.0)
            if self._worker.is_alive():
                self._emit({"type": "warning", "message": "正在等待当前检测结束后释放相机，通讯监听已停止"})
                return
        self._worker = None
        self._release_input()
        self._set_state("STOPPED")

    def _release_input(self) -> None:
        if self._camera is not None:
            try:
                self._camera.close()
            except Exception as exc:
                self._emit({"type": "warning", "message": f"相机关闭异常：{exc}"})
        self._camera = None
        self._algorithm = None

    def _on_modbus_event(self, event: dict[str, Any]) -> None:
        self._record_event(event)

    @staticmethod
    def _modbus_event(context: ModbusRequestContext | None) -> dict[str, Any] | None:
        if context is None:
            return None
        return {
            "transaction_id": context.transaction_id,
            "client_host": context.client_host,
            "client_port": context.client_port,
            "function": context.function,
            "address": context.address,
            "value": context.value,
        }

    def _phase_event(self, request: InspectionRequest, phase: str, **fields: Any) -> None:
        event = {
            "type": "phase",
            "phase": phase,
            "request_id": request.request_id,
            "recipe": f"top{request.recipe}",
            "trigger_source": request.trigger_source,
            "modbus": self._modbus_event(request.modbus),
        }
        event.update(fields)
        self._record_event(event)

    def _next_source(self, request: InspectionRequest) -> tuple[Path, dict[str, Any]]:
        if self.config.source_mode == "folder":
            if request.explicit_source is not None:
                return request.explicit_source, {}
            source = self._replay_images[self._replay_index % len(self._replay_images)]
            self._replay_index += 1
            return source, {}
        date_dir = (self.config.raw_dir or self.config.output_dir / "source") / datetime.now().strftime("%Y%m%d")
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        capture_stem = f"{stamp}_top{request.recipe}_req{request.request_id:06d}"
        target_gain = self.config.camera.top1_gain if request.recipe == 1 else self.config.camera.top2_gain
        actual_gain = self._camera.set_gain(target_gain)
        source = self._camera.trigger_and_save_bmp(
            date_dir / f"{capture_stem}.bmp",
            self.config.camera.frame_timeout_ms,
        )
        return source, {
            "camera_gain_target": target_gain,
            "camera_gain_readback": actual_gain,
            "camera_exposure_time_us": self.config.camera.exposure_time_us,
        }

    def _timeout_request(
        self,
        request: InspectionRequest,
        source: Path | None,
        started: float,
        timed_out: threading.Event,
    ) -> None:
        with self._state_lock:
            if timed_out.is_set() or self._stop.is_set() or self._state != "PROCESSING":
                return
            timed_out.set()
            if self._plc is not None:
                result_word, angle_word = self._plc.publish_result(False, None)
                plc_status = "PUBLISHED"
            else:
                result_word, angle_word = RESULT_NG, NO_ANGLE
                plc_status = "DISABLED"

        reason = f"算法处理超时（超过{self.config.processing_timeout_s:g}秒），本件已判NG，等待本次算法结束后恢复就绪"
        debug_path = self._fallback_debug(source, request.request_id)
        event = {
            "type": "result",
            "request_id": request.request_id,
            "recipe": f"top{request.recipe}",
            "plc_angle_word": angle_word,
            "plc_result_word": result_word,
            "plc_write_status": plc_status,
            "ok": False,
            "result": "NG",
            "class_name": "TIMEOUT",
            "timeout_stage": "algorithm",
            "angle": "",
            "reason": reason,
            "source": str(source) if source else "",
            "debug_path": str(debug_path) if debug_path else "",
            "archive_status": "SAVED" if debug_path and debug_path.is_file() else "FAILED",
            "trigger_source": request.trigger_source,
            "modbus": self._modbus_event(request.modbus),
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
        }
        self._phase_event(request, "failed", reason=reason, timeout_s=self.config.processing_timeout_s, archive_status=event["archive_status"])
        self._record_event(event)

    def _worker_loop(self) -> None:
        while not self._stop.is_set():
            try:
                request = self._requests.get(timeout=0.2)
            except Empty:
                continue
            request_id = request.request_id
            recipe = request.recipe
            started = time.perf_counter()
            source: Path | None = None
            timed_out = threading.Event()
            timeout_timer: threading.Timer | None = None
            try:
                self._phase_event(request, "acquisition_started")
                source, acquisition_settings = self._next_source(request)
                acquired = time.perf_counter()
                self._phase_event(
                    request,
                    "acquisition_completed",
                    source=str(source),
                    source_status="REPLAYED" if self.config.source_mode == "folder" else "SAVED",
                    elapsed_ms=round((acquired - started) * 1000, 1),
                    **acquisition_settings,
                )
                date_dir = (self.config.result_dir or self.config.output_dir / "results") / datetime.now().strftime("%Y%m%d")
                if self.config.source_mode == "mvs":
                    debug_path = date_dir / f"{source.stem}_debug.jpg"
                else:
                    debug_stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
                    source_label = "".join(
                        char if char.isalnum() or char in "-_" else "_"
                        for char in source.stem
                    )[:48]
                    debug_path = date_dir / f"{debug_stamp}_top{recipe}_req{request_id:06d}_{source_label}_debug.jpg"
                assert self._algorithm is not None
                self._phase_event(
                    request,
                    "algorithm_started",
                    source=str(source),
                    timeout_enabled=self.config.source_mode == "mvs",
                    timeout_s=self.config.processing_timeout_s if self.config.source_mode == "mvs" else None,
                )
                if self.config.source_mode == "mvs":
                    timeout_timer = threading.Timer(
                        self.config.processing_timeout_s,
                        self._timeout_request,
                        args=(request, source, started, timed_out),
                    )
                    timeout_timer.daemon = True
                    timeout_timer.start()
                algorithm_started = time.perf_counter()
                try:
                    result = self._algorithm.process_one(source, debug_path, recipe)
                finally:
                    algorithm_finished = time.perf_counter()
                    if timeout_timer is not None:
                        timeout_timer.cancel()
                        # 等超时NG记录完成，再恢复就绪，避免旧结果跨到下一次触发。
                        timeout_timer.join()
                if timed_out.is_set():
                    self._phase_event(request, "late_result_ignored", reason="本件已超时判NG，迟到结果已忽略",
                                      timings_ms=result.get("timings_ms"),
                                      box_timings_ms=result.get("box_timings_ms"))
                    continue
                self._phase_event(request, "algorithm_completed", debug_path=str(debug_path))
                event = self._result_event(request_id, source, debug_path, result, started)
                event["recipe"] = f"top{recipe}"
                event["trigger_source"] = request.trigger_source
                event["modbus"] = self._modbus_event(request.modbus)
                event["archive_status"] = "SAVED" if debug_path.is_file() else "FAILED"
                event.update(acquisition_settings)
                publish_started = time.perf_counter()
                with self._state_lock:
                    if self._plc is not None and not self._stop.is_set():
                        event["plc_result_word"], event["plc_angle_word"] = self._plc.publish_result(
                            bool(event.get("ok")), event.get("plc_angle", event.get("angle")))
                        event["plc_write_status"] = "PUBLISHED"
                    else:
                        event["plc_result_word"] = RESULT_NONE
                        event["plc_angle_word"] = NO_ANGLE
                        event["plc_write_status"] = "DISABLED"
                self._phase_event(
                    request,
                    "result_published",
                    plc_result_word=event["plc_result_word"],
                    plc_angle_word=event["plc_angle_word"],
                    plc_write_status=event["plc_write_status"],
                )
                event["runtime_timings_ms"] = {
                    "acquisition": round((acquired - started) * 1000, 1),
                    "algorithm": round((algorithm_finished - algorithm_started) * 1000, 1),
                    "publish": round((time.perf_counter() - publish_started) * 1000, 1),
                    "total": round((time.perf_counter() - started) * 1000, 1),
                }
                self._record_event(event)
            except Exception as exc:
                if timed_out.is_set():
                    self._phase_event(request, "late_error_ignored", reason=str(exc))
                    continue
                with self._state_lock:
                    if self._plc is not None:
                        result_word, angle = self._plc.publish_result(False, None)
                    else:
                        result_word, angle = RESULT_NG, NO_ANGLE
                debug_path = self._fallback_debug(source, request_id)
                event = {
                    "type": "result",
                    "request_id": request_id,
                    "recipe": f"top{recipe}",
                    "plc_angle_word": angle,
                    "plc_result_word": result_word,
                    "plc_write_status": "PUBLISHED" if self._plc is not None else "DISABLED",
                    "ok": False,
                    "result": "NG",
                    "class_name": "ERROR",
                    "angle": "",
                    "reason": f"运行异常：{exc}",
                    "source": str(source) if source else "",
                    "debug_path": str(debug_path) if debug_path else "",
                    "archive_status": "SAVED" if debug_path and debug_path.is_file() else "FAILED",
                    "trigger_source": request.trigger_source,
                    "modbus": self._modbus_event(request.modbus),
                    "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
                }
                self._phase_event(request, "failed", reason=str(exc), archive_status=event["archive_status"])
                self._record_event(event)
            finally:
                with self._state_lock:
                    if not self._stop.is_set():
                        if timed_out.is_set():
                            self._phase_event(request, "timeout_recovered", reason="旧算法已结束，本件NG保持，等待下一次触发")
                        self._set_state("READY")
        self._release_input()
        self._set_state("STOPPED")

    @staticmethod
    def _result_event(request_id: int, source: Path, debug_path: Path, result: dict[str, Any], started: float) -> dict[str, Any]:
        event = dict(result)
        circle = event.get("circle") or {}
        event.update({
            "type": "result",
            "request_id": request_id,
            "ok": event.get("result") == "OK",
            "source": str(source),
            "debug_path": str(debug_path),
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 1),
            "circle": {k: float(v) for k, v in circle.items()} if isinstance(circle, dict) else circle,
        })
        return event

    def _write_event(self, event: dict[str, Any]) -> None:
        event.setdefault("created_at", datetime.now().astimezone().isoformat(timespec="seconds"))
        log_dir = self.config.output_dir / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        target = log_dir / f"events-{datetime.now().strftime('%Y%m%d')}.jsonl"
        with target.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, ensure_ascii=False, default=str) + "\n")

    def _record_event(self, event: dict[str, Any]) -> None:
        self._write_event(event)
        self._emit(event)

    def _managed_roots(self) -> list[tuple[str, Path]]:
        roots = [
            ("source", self.config.raw_dir or self.config.output_dir / "source"),
            ("results", self.config.result_dir or self.config.output_dir / "results"),
            ("logs", self.config.output_dir / "logs"),
        ]
        unique: list[tuple[str, Path]] = []
        seen: set[str] = set()
        for name, path in roots:
            key = str(path.resolve()).casefold()
            if key not in seen:
                seen.add(key)
                unique.append((name, path))
        return unique

    def _cleanup_expired_data(self) -> None:
        today = datetime.now().date()
        cutoff = today.toordinal() - self.config.retention_days + 1
        marker = self.config.output_dir / ".retention-started"
        if not marker.exists():
            marker.write_text(datetime.now().date().isoformat(), encoding="ascii")
        try:
            retention_start = datetime.strptime(marker.read_text(encoding="ascii").strip(), "%Y-%m-%d").date().toordinal()
        except (OSError, ValueError):
            self._emit({"type": "warning", "message": "历史数据留存起始标记无效；本次跳过自动清理"})
            return
        removed = 0
        candidates: list[tuple[int, Path]] = []
        for folder_name, root in self._managed_roots():
            if not root.is_dir() or self._is_reparse_point(root):
                continue
            for item in root.iterdir():
                if self._is_reparse_point(item):
                    continue
                name = item.name
                if folder_name == "logs":
                    if not item.is_file() or not name.startswith("events-") or item.suffix != ".jsonl":
                        continue
                    date_text = item.stem.removeprefix("events-")
                else:
                    if not item.is_dir():
                        continue
                    date_text = name
                try:
                    day = datetime.strptime(date_text, "%Y%m%d").date()
                except ValueError:
                    continue
                if day.toordinal() < retention_start:
                    continue
                if day.toordinal() < cutoff:
                    if self._remove_managed_path(item):
                        removed += 1
                else:
                    candidates.append((day.toordinal(), item))

        max_bytes = int(self.config.retention_max_gb * 1024**3)
        current_bytes = self._managed_data_size()

        self._emit({
            "type": "retention",
            "days": self.config.retention_days,
            "max_gb": self.config.retention_max_gb,
            "removed_paths": removed,
            "remaining_bytes": current_bytes,
        })
        if current_bytes > max_bytes:
            self._emit({"type": "warning", "message": "数据目录已超过容量上限；保留天数内的数据不会提前删除，请检查磁盘或调整容量上限。"})

    def _managed_data_size(self) -> int:
        total = 0
        for _, root in self._managed_roots():
            if root.is_dir() and not self._is_reparse_point(root):
                total += self._path_size(root)
        return total

    def _path_size(self, path: Path) -> int:
        if self._is_reparse_point(path):
            return 0
        if path.is_file():
            try:
                return path.stat().st_size
            except OSError:
                return 0
        total = 0
        try:
            for child in path.iterdir():
                total += self._path_size(child)
        except OSError:
            return total
        return total

    def _remove_managed_path(self, path: Path) -> bool:
        try:
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
            return True
        except OSError as exc:
            self._emit({"type": "warning", "message": f"自动清理失败：{path.name}；{exc}"})
            return False

    @staticmethod
    def _is_reparse_point(path: Path) -> bool:
        try:
            attrs = path.lstat().st_file_attributes
        except (AttributeError, OSError):
            return path.is_symlink()
        return bool(attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT) or path.is_symlink()

    def _fallback_debug(self, source: Path | None, request_id: int) -> Path | None:
        if source is None or not source.is_file():
            return None
        target = (self.config.result_dir or self.config.output_dir / "results") / datetime.now().strftime("%Y%m%d") / f"request_{request_id:06d}_{datetime.now():%H%M%S_%f}_error{source.suffix.lower()}"
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copy2(source, target)
            return target
        except Exception:
            return None

