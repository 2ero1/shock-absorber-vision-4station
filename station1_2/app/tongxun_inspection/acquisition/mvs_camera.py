from __future__ import annotations

"""Hikrobot MVS camera acquisition."""

import importlib
import sys
import threading
from ctypes import POINTER, byref, cast, memset, sizeof
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any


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
        super().__init__(f"{operation}失败：0x{self.error_code:08x}")


class CameraNotBoundError(CameraError):
    pass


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
    directory = str(Path(import_dir))
    if not Path(directory).is_dir():
        raise FileNotFoundError(f"MVS Python接口目录不存在：{directory}")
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
            ret = self.camera.MV_CC_SaveImageToFileEx2(image, save, str(path))
            if ret != 0:
                if (ret & 0xFFFFFFFF) == 0x80000211:
                    raise _sdk_error("保存BMP", ret)
                raise CameraError(f"保存BMP失败：0x{ret:08x}")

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

    def close(self) -> None:
        with self._lock:
            try:
                self.backend.close()
            finally:
                self.device = None

