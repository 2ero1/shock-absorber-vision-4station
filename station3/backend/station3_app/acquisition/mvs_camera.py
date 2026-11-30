from __future__ import annotations

"""Hikrobot MVS camera acquisition."""

import importlib
import os
import winreg
import shutil
import sys
import tempfile
import threading
from ctypes import POINTER, byref, cast, memset, sizeof
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any


_DLL_DIRECTORY_HANDLES: list[object] = []


class CameraError(RuntimeError):
    pass


class CameraDisconnectedError(CameraError):
    def __init__(self, operation: str, error_code: int) -> None:
        self.operation = operation
        self.error_code = error_code & 0xFFFFFFFF
        super().__init__(
            f"{operation}失败：0x{self.error_code:08x}（设备已断开连接）"
        )


class CameraOpenError(CameraError):
    """Structured MVS open/handle failure, including the SDK error code."""

    def __init__(self, operation: str, error_code: int) -> None:
        self.operation = operation
        self.error_code = error_code & 0xFFFFFFFF
        detail = {
            0x80000203: "设备无访问权限，可能已被MVS或其他相机软件占用",
            0x80000204: "设备忙或网络已断开",
            0x80000207: "GigE驱动未绑定",
            0x80000211: "设备已断开连接",
        }.get(self.error_code, "未知MVS错误")
        super().__init__(f"{operation}失败：{detail}（0x{self.error_code:08x}）")


class CameraNotBoundError(CameraError):
    pass


def _registry_install_dirs() -> list[Path]:
    values: list[Path] = []
    for hive, view in (
        (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_64KEY),
        (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_32KEY),
    ):
        for key_name in (
            r"SOFTWARE\Hikrobot\MVS",
            r"SOFTWARE\Hikrobot\MVS\Runtime",
            r"SOFTWARE\MVS",
        ):
            try:
                with winreg.OpenKey(hive, key_name, 0, winreg.KEY_READ | view) as key:
                    for value_name in ("InstallDir", "InstallPath", "Path", "MVSPath"):
                        try:
                            value, _ = winreg.QueryValueEx(key, value_name)
                        except OSError:
                            continue
                        if isinstance(value, str) and value.strip():
                            values.append(Path(value.strip()))
            except OSError:
                continue
    return values


def find_mvs_import_dir(configured: Path | str | None = None) -> Path | None:
    """Find the MVS Python wrapper without assuming one vendor install path."""
    candidates: list[Path] = []
    if configured:
        candidates.append(Path(configured))
    module_dir = Path(__file__).resolve().parents[2] / "vendor" / "MVS" / "MvImport"
    candidates.append(module_dir)
    for name in ("MVS_ROOT", "MVS_HOME", "HIKROBOT_MVS"):
        value = os.environ.get(name)
        if value:
            candidates.append(Path(value))
    candidates.extend(_registry_install_dirs())
    for root in (
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")),
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")),
        Path(r"C:\MVS"),
        Path(r"D:\MVS"),
    ):
        candidates.extend((root, root / "Development", root / "Development" / "Samples" / "Python"))

    seen: set[Path] = set()
    for candidate in candidates:
        candidate = candidate.expanduser()
        paths = [candidate, candidate / "MvImport", candidate / "Python" / "MvImport",
                 candidate / "Development" / "Samples" / "Python" / "MvImport"]
        for path in paths:
            path = path.resolve()
            if path in seen:
                continue
            seen.add(path)
            if (path / "MvCameraControl_class.py").is_file():
                return path
    return None


def _mvs_search_roots(configured: Path | str | None = None) -> list[Path]:
    roots: list[Path] = []

    def add(value: Path | str) -> None:
        path = Path(value).expanduser()
        if path not in roots:
            roots.append(path)

    if configured:
        configured_path = Path(configured).expanduser()
        add(configured_path)
        for parent in configured_path.parents:
            if "mvs" in str(parent).lower() or "hikrobot" in str(parent).lower():
                add(parent)
    for name in ("MVS_ROOT", "MVS_HOME", "HIKROBOT_MVS"):
        value = os.environ.get(name)
        if value:
            add(value)
    for value in _registry_install_dirs():
        add(value)
        for parent in Path(value).parents:
            if "mvs" in str(parent).lower() or "hikrobot" in str(parent).lower():
                add(parent)
    for value in os.environ.get("PATH", "").split(os.pathsep):
        if value and ("mvs" in value.lower() or "hikrobot" in value.lower()):
            add(value)
    for root in (
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")),
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")),
        Path(r"C:\MVS"),
        Path(r"D:\MVS"),
    ):
        add(root / "MVS")
        add(root / "Hikrobot")
        add(root)
    return roots


def find_mvs_runtime_dir(configured: Path | str | None = None) -> Path | None:
    """Find the native MVS DLL directory independently from the Python wrapper."""
    probes: list[Path] = []
    for root in _mvs_search_roots(configured):
        probes.extend((
            root,
            root / "Runtime",
            root / "Runtime" / "Win64",
            root / "Runtime" / "Win32",
            root / "Bin",
            root / "Bin" / "Win64",
            root / "Bin" / "Win32",
            root / "Development" / "Bin",
            root / "Development" / "Bin" / "Win64",
            root / "Development" / "Bin" / "Win32",
        ))
        if "mvs" in str(root).lower() or "hikrobot" in str(root).lower():
            try:
                probes.extend(item.parent for item in root.rglob("MvCameraControl.dll"))
            except OSError:
                pass
    path_dll = shutil.which("MvCameraControl.dll")
    if path_dll:
        probes.append(Path(path_dll).parent)
    seen: set[Path] = set()
    for directory in probes:
        directory = directory.resolve()
        if directory in seen:
            continue
        seen.add(directory)
        dll = directory / "MvCameraControl.dll"
        if dll.is_file() and _dll_matches_python(dll):
            return directory
    return None


def _dll_matches_python(path: Path) -> bool:
    """Check the PE machine field so a 64-bit Python never loads Win32 MVS."""
    try:
        with path.open("rb") as stream:
            stream.seek(0x3C)
            offset = int.from_bytes(stream.read(4), "little")
            stream.seek(offset + 4)
            machine = int.from_bytes(stream.read(2), "little")
    except (OSError, ValueError):
        return False
    expected = 0x8664 if sys.maxsize > 2**32 else 0x014C
    return machine == expected


def _sdk_error(operation: str, error_code: int) -> CameraError:
    normalized = error_code & 0xFFFFFFFF
    if normalized == 0x80000211:
        return CameraDisconnectedError(operation, normalized)
    return CameraError(f"{operation}失败：0x{normalized:08x}")


@dataclass(frozen=True)
class DeviceInfo:
    serial: str
    model: str
    ip: str
    native: Any


def _decode_char_array(value: Any) -> str:
    raw = memoryview(value).tobytes().split(b"\0", 1)[0]
    for encoding in ("gbk", "utf-8", "latin-1"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", errors="replace")


def load_mvs_sdk(import_dir: Path | str) -> ModuleType:
    resolved = find_mvs_import_dir(import_dir)
    directory = str(resolved or Path(import_dir))
    if not Path(directory).is_dir():
        raise FileNotFoundError(f"MVS Python接口目录不存在：{directory}")
    runtime_dir = find_mvs_runtime_dir(resolved or import_dir)
    if runtime_dir is None:
        raise FileNotFoundError("未找到MVS原生运行库MvCameraControl.dll，请确认已安装MVS x64运行库")
    os.environ["MVCAM_COMMON_RUNENV"] = str(runtime_dir.parent)
    if hasattr(os, "add_dll_directory"):
        try:
            _DLL_DIRECTORY_HANDLES.append(os.add_dll_directory(str(runtime_dir)))
        except OSError:
            pass
    path_parts = os.environ.get("PATH", "").split(os.pathsep)
    if str(runtime_dir) not in path_parts:
        os.environ["PATH"] = str(runtime_dir) + os.pathsep + os.environ.get("PATH", "")
    inserted = directory not in sys.path
    if inserted:
        sys.path.insert(0, directory)
    try:
        return importlib.import_module("MvCameraControl_class")
    finally:
        if inserted and sys.path and sys.path[0] == directory:
            sys.path.pop(0)


class HikrobotBackend:
    def __init__(
        self,
        sdk: ModuleType | None = None,
        mvs_import_dir: Path | str | None = None,
    ) -> None:
        if sdk is None and mvs_import_dir is None:
            raise ValueError("必须配置MVS Python接口目录")
        self.sdk = sdk or load_mvs_sdk(mvs_import_dir)
        self.camera: Any | None = None
        self._initialized = False
        self._grabbing = False
        self._device_list: Any | None = None
        self._lock = threading.RLock()
        self.last_close_error: str | None = None

    def _initialize(self) -> None:
        with self._lock:
            if self._initialized:
                return
            ret = self.sdk.MvCamera.MV_CC_Initialize()
            if ret != 0:
                raise CameraError(f"MVS SDK初始化失败：0x{ret:08x}")
            self._initialized = True

    def enumerate_devices(self) -> list[DeviceInfo]:
        with self._lock:
            self._initialize()
            device_list = self.sdk.MV_CC_DEVICE_INFO_LIST()
            ret = self.sdk.MvCamera.MV_CC_EnumDevices(self.sdk.MV_GIGE_DEVICE, device_list)
            if ret != 0:
                raise CameraError(f"枚举GigE相机失败：0x{ret:08x}")
            self._device_list = device_list
            devices: list[DeviceInfo] = []
            for index in range(device_list.nDeviceNum):
                native = cast(
                    device_list.pDeviceInfo[index],
                    POINTER(self.sdk.MV_CC_DEVICE_INFO),
                ).contents
                if native.nTLayerType != self.sdk.MV_GIGE_DEVICE:
                    continue
                gige = native.SpecialInfo.stGigEInfo
                current_ip = int(gige.nCurrentIp)
                ip = ".".join(
                    str((current_ip >> shift) & 0xFF) for shift in (24, 16, 8, 0)
                )
                devices.append(
                    DeviceInfo(
                        serial=_decode_char_array(gige.chSerialNumber),
                        model=_decode_char_array(gige.chModelName),
                        ip=ip,
                        native=native,
                    )
                )
            return devices

    def open(
        self,
        device: DeviceInfo,
        trigger_source: str,
        exposure_time_us: float,
        gain: float,
    ) -> None:
        with self._lock:
            # Reconnects must never leave the previous SDK object alive.  A
            # fresh candidate has already initialized the SDK during device
            # enumeration, so avoid an unnecessary finalize/initialize cycle.
            if self.camera is not None or self._grabbing:
                self.close()
            else:
                self._initialize()
            camera = self.sdk.MvCamera()
            ret = camera.MV_CC_CreateHandle(device.native)
            if ret != 0:
                raise CameraOpenError("创建相机句柄", ret)
            started = False
            try:
                ret = camera.MV_CC_OpenDevice(self.sdk.MV_ACCESS_Exclusive, 0)
                if ret != 0:
                    raise (
                        _sdk_error("打开相机", ret)
                        if (ret & 0xFFFFFFFF) == 0x80000211
                        else CameraOpenError("打开相机", ret)
                    )
                packet_size = camera.MV_CC_GetOptimalPacketSize()
                if int(packet_size) > 0:
                    camera.MV_CC_SetIntValue("GevSCPSPacketSize", int(packet_size))
                for name in ("ExposureAuto", "GainAuto"):
                    ret = camera.MV_CC_SetEnumValueByString(name, "Off")
                    if ret != 0:
                        raise CameraError(f"关闭{name}失败：0x{ret:08x}")
                for name, value in (
                    ("ExposureTime", float(exposure_time_us)),
                    ("Gain", float(gain)),
                ):
                    ret = camera.MV_CC_SetFloatValue(name, value)
                    if ret != 0:
                        raise CameraError(f"设置{name}失败：0x{ret:08x}")
                ret = camera.MV_CC_SetEnumValueByString("TriggerMode", "On")
                if ret != 0:
                    raise CameraError(f"设置TriggerMode失败：0x{ret:08x}")
                ret = camera.MV_CC_SetEnumValueByString("TriggerSource", trigger_source)
                if ret != 0:
                    raise CameraError(f"设置TriggerSource失败：0x{ret:08x}")
                ret = camera.MV_CC_StartGrabbing()
                if ret != 0:
                    raise CameraError(f"开始取流失败：0x{ret:08x}")
                started = True
            except Exception:
                # Cleanup is deliberately best-effort here: preserve the
                # original SDK error while ensuring the local handle is not
                # left behind to block the next recovery attempt.
                for method_name, should_call in (
                    ("MV_CC_StopGrabbing", started),
                    ("MV_CC_CloseDevice", True),
                    ("MV_CC_DestroyHandle", True),
                ):
                    if not should_call:
                        continue
                    try:
                        getattr(camera, method_name)()
                    except Exception:
                        pass
                raise
            self.camera = camera
            self._grabbing = True

    def trigger(self) -> None:
        with self._lock:
            if self.camera is None:
                raise CameraError("相机未连接")
            ret = self.camera.MV_CC_SetCommandValue("TriggerSoftware")
            if ret != 0:
                raise _sdk_error("软件触发", ret)

    def set_gain(self, gain: float) -> float:
        """在取流状态下切换Gain，并回读相机实际接受的值。"""
        with self._lock:
            if self.camera is None:
                raise CameraError("相机未连接")
            ret = self.camera.MV_CC_SetFloatValue("Gain", float(gain))
            if ret != 0:
                raise CameraError(f"设置Gain失败：0x{ret:08x}")
            value = self.sdk.MVCC_FLOATVALUE()
            memset(byref(value), 0, sizeof(value))
            ret = self.camera.MV_CC_GetFloatValue("Gain", value)
            if ret != 0:
                raise CameraError(f"回读Gain失败：0x{ret:08x}")
            return float(value.fCurValue)

    def get_frame(self, timeout_ms: int) -> Any:
        with self._lock:
            if self.camera is None:
                raise CameraError("相机未连接")
            frame = self.sdk.MV_FRAME_OUT()
            memset(byref(frame), 0, sizeof(frame))
            ret = self.camera.MV_CC_GetImageBuffer(frame, int(timeout_ms))
            if ret != 0 or not frame.pBufAddr:
                if (ret & 0xFFFFFFFF) == 0x80000211:
                    raise _sdk_error("取图", ret)
                raise CameraError(f"取图超时或失败：0x{ret:08x}")
            return frame

    def save_bmp(self, frame: Any, path: Path) -> None:
        with self._lock:
            if self.camera is None:
                raise CameraError("相机未连接")
            path.parent.mkdir(parents=True, exist_ok=True)
            image = self.sdk.MV_CC_IMAGE()
            memset(byref(image), 0, sizeof(image))
            info = frame.stFrameInfo
            image.nWidth = int(info.nExtendWidth or info.nWidth)
            image.nHeight = int(info.nExtendHeight or info.nHeight)
            image.enPixelType = info.enPixelType
            image.pImageBuf = frame.pBufAddr
            image.nImageBufSize = info.nFrameLenEx
            image.nImageLen = info.nFrameLenEx
            save = self.sdk.MV_CC_SAVE_IMAGE_PARAM()
            memset(byref(save), 0, sizeof(save))
            save.enImageType = self.sdk.MV_Image_Bmp
            save.iMethodValue = 1
            save.nQuality = 95
            save.nEndian = 0
            # MVS Python wrapper encodes its output path as ASCII.
            temp_root = Path(path.resolve().anchor) / "station3_capture_temp"
            temp_root.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="frame_", dir=temp_root) as folder:
                temp_path = Path(folder) / "capture.bmp"
                ret = self.camera.MV_CC_SaveImageToFileEx2(image, save, str(temp_path))
                if ret != 0:
                    if (ret & 0xFFFFFFFF) == 0x80000211:
                        raise _sdk_error("保存BMP", ret)
                    raise CameraError(f"保存BMP失败：0x{ret:08x}")
                shutil.move(str(temp_path), str(path))

    def free_frame(self, frame: Any) -> None:
        with self._lock:
            if self.camera is not None:
                self.camera.MV_CC_FreeImageBuffer(frame)

    def close(self) -> None:
        with self._lock:
            errors: list[str] = []
            camera = self.camera
            self.camera = None
            was_grabbing = self._grabbing
            self._grabbing = False
            if camera is not None:
                for method_name, should_call in (
                    ("MV_CC_StopGrabbing", was_grabbing),
                    ("MV_CC_CloseDevice", True),
                    ("MV_CC_DestroyHandle", True),
                ):
                    if not should_call:
                        continue
                    try:
                        getattr(camera, method_name)()
                    except Exception as exc:
                        errors.append(f"{method_name}:{exc}")
            if self._initialized:
                try:
                    self.sdk.MvCamera.MV_CC_Finalize()
                except Exception as exc:
                    errors.append(f"MV_CC_Finalize:{exc}")
            self._initialized = False
            self._device_list = None
            self.last_close_error = "; ".join(errors) if errors else None


class MvsCamera:
    def __init__(
        self,
        backend: Any | None = None,
        mvs_import_dir: Path | str | None = None,
    ) -> None:
        self.backend = backend or HikrobotBackend(mvs_import_dir=mvs_import_dir)
        self.device: DeviceInfo | None = None
        self.trigger_source = "Software"
        self._lock = threading.RLock()

    def enumerate_devices(self) -> list[DeviceInfo]:
        return self.backend.enumerate_devices()

    def connect(
        self,
        serial: str,
        trigger_source: str = "Software",
        exposure_time_us: float = 4000.0,
        gain: float = 6.0,
    ) -> DeviceInfo:
        with self._lock:
            normalized = serial.strip()
            if not normalized:
                raise CameraNotBoundError("工位一相机序列号为空，禁止自动连接第一台相机")
            self.close()
            devices = self.enumerate_devices()
            matches = [device for device in devices if device.serial == normalized]
            if not matches:
                raise CameraNotBoundError(f"未找到序列号为{normalized}的相机")
            if len(matches) != 1:
                raise CameraNotBoundError(f"序列号{normalized}匹配到多台相机")
            self.trigger_source = trigger_source
            self.backend.open(matches[0], trigger_source, exposure_time_us, gain)
            self.device = matches[0]
            return matches[0]

    def trigger_and_save_bmp(self, path: Path | str, timeout_ms: int) -> Path:
        with self._lock:
            if self.device is None:
                raise CameraError("相机未连接")
            if self.trigger_source.lower() == "software":
                self.backend.trigger()
            frame = self.backend.get_frame(timeout_ms)
            try:
                destination = Path(path)
                self.backend.save_bmp(frame, destination)
                return destination
            finally:
                self.backend.free_frame(frame)

    def set_gain(self, gain: float) -> float:
        with self._lock:
            if self.device is None:
                raise CameraError("相机未连接")
            return float(self.backend.set_gain(float(gain)))

    def close(self) -> None:
        with self._lock:
            try:
                self.backend.close()
            finally:
                self.device = None

