from __future__ import annotations

"""工位4的最小 MVS SDK 采集适配器。

只负责设备枚举、Software Trigger、取一帧并保存 BMP；不包含任何产品算法。
真实 MVS Python 接口目录由 station4.json 配置，未安装 SDK 时返回清晰错误。
"""

import importlib
import os
import shutil
import sys
import tempfile
import cv2
import numpy as np
from ctypes import POINTER, byref, c_ubyte, cast, memset, sizeof, string_at
from pathlib import Path

_dll_directories = []


class MvsCameraError(RuntimeError):
    pass


def _error_text(operation: str, ret: int) -> str:
    code = ret & 0xFFFFFFFF
    if code == 0x80000215:
        return f"{operation}失败：0x{code:08x}（MVS UDP连接失败，请检查相机网卡/子网、防火墙、MVS占用和相机供电）"
    if code == 0x80000203:
        return f"{operation}失败：0x{code:08x}（设备无访问权限，可能被MVS或其他进程占用）"
    return f"{operation}失败：0x{code:08x}"


def _load_sdk(import_dir: Path, runtime_dir: Path | None = None):
    if not import_dir.is_dir():
        raise MvsCameraError(f"MVS Python接口目录不存在：{import_dir}")
    candidates = []
    if runtime_dir is not None:
        if not (runtime_dir / "MvCameraControl.dll").is_file():
            raise MvsCameraError(f"配置的MVS原生运行库目录中没有MvCameraControl.dll：{runtime_dir}")
        candidates.append(runtime_dir)
    env_root = os.environ.get("MVCAM_COMMON_RUNENV")
    if env_root:
        env = Path(env_root)
        candidates.extend((env / "Runtime" / "Win64_x64", env / "Win64_x64", env))
    for name in ("CommonProgramFiles", "CommonProgramFiles(x86)"):
        if os.environ.get(name):
            candidates.append(Path(os.environ[name]) / "MVS" / "Runtime" / "Win64_x64")
    candidates.extend(Path(item.strip('"')) for item in os.environ.get("PATH", "").split(os.pathsep) if item.strip())
    runtime_path = next((item.resolve() for item in candidates if (item / "MvCameraControl.dll").is_file()), None)
    if runtime_path is not None:
        # 厂商包装器使用winmode=0；同时更新当前Worker的PATH和新式DLL搜索目录。
        os.environ["PATH"] = str(runtime_path) + os.pathsep + os.environ.get("PATH", "")
        if hasattr(os, "add_dll_directory"):
            _dll_directories.append(os.add_dll_directory(str(runtime_path)))
    path = str(import_dir)
    inserted = path not in sys.path
    if inserted:
        sys.path.insert(0, path)
    try:
        sdk = importlib.import_module("MvCameraControl_class")
        sdk.STATION4_RUNTIME_DIR = str(runtime_path) if runtime_path is not None else "系统DLL搜索路径"
        return sdk
    except Exception as exc:
        raise MvsCameraError(f"加载MVS接口失败：{exc}；原生运行库目录={runtime_path or '未找到'}。请确认已安装64位MVS；自定义位置可在station4.json的mvs_runtime_dir指定包含MvCameraControl.dll的目录。") from exc
    finally:
        if inserted and sys.path and sys.path[0] == path:
            sys.path.pop(0)


def _chars(value) -> str:
    raw = memoryview(value).tobytes().split(b"\0", 1)[0]
    return raw.decode("gbk", errors="replace")


class MvsCamera:
    def __init__(self, import_dir: Path, runtime_dir: Path | None = None):
        self.sdk = _load_sdk(import_dir, runtime_dir)
        self.camera = None
        self.device = None
        self.initialized = False
        self.grabbing = False

    def _init(self):
        if self.initialized:
            return
        ret = self.sdk.MvCamera.MV_CC_Initialize()
        if ret != 0:
            raise MvsCameraError(_error_text("MVS SDK初始化", ret))
        self.initialized = True

    def connect(self, serial: str, exposure_us: float, gain: float):
        self._init()
        devices = self.sdk.MV_CC_DEVICE_INFO_LIST()
        ret = self.sdk.MvCamera.MV_CC_EnumDevices(self.sdk.MV_GIGE_DEVICE, devices)
        if ret != 0:
            raise MvsCameraError(_error_text("枚举GigE相机", ret))
        wanted = serial.strip()
        selected = None
        for index in range(devices.nDeviceNum):
            native = cast(devices.pDeviceInfo[index], POINTER(self.sdk.MV_CC_DEVICE_INFO)).contents
            if native.nTLayerType != self.sdk.MV_GIGE_DEVICE:
                continue
            current = _chars(native.SpecialInfo.stGigEInfo.chSerialNumber)
            if current == wanted:
                selected = native
                break
        if selected is None:
            raise MvsCameraError(f"未找到序列号为{wanted}的GigE相机")
        cam = self.sdk.MvCamera()
        try:
            ret = cam.MV_CC_CreateHandle(selected)
            if ret != 0:
                raise MvsCameraError(_error_text("创建相机句柄", ret))
            ret = cam.MV_CC_OpenDevice(self.sdk.MV_ACCESS_Exclusive, 0)
            if ret != 0:
                raise MvsCameraError(_error_text("打开相机", ret))
            packet = cam.MV_CC_GetOptimalPacketSize()
            if int(packet) > 0:
                cam.MV_CC_SetIntValue("GevSCPSPacketSize", int(packet))
            for key in ("ExposureAuto", "GainAuto"):
                ret = cam.MV_CC_SetEnumValueByString(key, "Off")
                if ret != 0:
                    raise MvsCameraError(_error_text(f"关闭{key}", ret))
            for key, value in (("ExposureTime", float(exposure_us)), ("Gain", float(gain))):
                ret = cam.MV_CC_SetFloatValue(key, value)
                if ret != 0:
                    raise MvsCameraError(_error_text(f"设置{key}={value}", ret))
            for key, value in (("TriggerMode", "On"), ("TriggerSource", "Software")):
                ret = cam.MV_CC_SetEnumValueByString(key, value)
                if ret != 0:
                    raise MvsCameraError(_error_text(f"设置{key}", ret))
            ret = cam.MV_CC_StartGrabbing()
            if ret != 0:
                raise MvsCameraError(_error_text("开始取流", ret))
        except Exception:
            for name in ("MV_CC_StopGrabbing", "MV_CC_CloseDevice", "MV_CC_DestroyHandle"):
                try:
                    getattr(cam, name)()
                except Exception:
                    pass
            raise
        self.camera = cam
        self.device = selected
        self.grabbing = True

    def trigger_save(self, path: Path, timeout_ms: int):
        if self.camera is None:
            raise MvsCameraError("相机未连接")
        ret = self.camera.MV_CC_SetCommandValue("TriggerSoftware")
        if ret != 0:
            raise MvsCameraError(f"软件触发失败：0x{ret & 0xFFFFFFFF:08x}")
        frame = self.sdk.MV_FRAME_OUT()
        memset(byref(frame), 0, sizeof(frame))
        ret = self.camera.MV_CC_GetImageBuffer(frame, int(timeout_ms))
        if ret != 0 or not frame.pBufAddr:
            raise MvsCameraError(f"取图失败或超时：0x{ret & 0xFFFFFFFF:08x}")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            info = frame.stFrameInfo
            width = int(info.nExtendWidth or info.nWidth)
            height = int(info.nExtendHeight or info.nHeight)
            frame_len = int(info.nFrameLenEx or info.nFrameLen)
            pixel_type = int(info.enPixelType)
            raw = string_at(frame.pBufAddr, frame_len)
            if pixel_type == 17301505 and len(raw) >= width * height:
                image = np.frombuffer(raw[:width * height], dtype=np.uint8).reshape(height, width)
                ok, encoded = cv2.imencode('.bmp', image)
                if not ok:
                    raise MvsCameraError(f"Mono8帧转BMP失败：宽={width}，高={height}，帧长={frame_len}")
                encoded.tofile(str(path))
                if not path.is_file() or path.stat().st_size < 1024:
                    raise MvsCameraError(f"BMP落盘为空：{path}；宽={width}，高={height}，像素格式={pixel_type}，帧长={frame_len}")
                return path
            buffer_size = width * height * 4 + 4096
            buffer = (c_ubyte * buffer_size)()
            save = self.sdk.MV_SAVE_IMAGE_PARAM_EX3()
            memset(byref(save), 0, sizeof(save))
            save.pData = frame.pBufAddr
            save.nDataLen = int(info.nFrameLenEx or info.nFrameLen)
            save.enPixelType = info.enPixelType
            save.nWidth = width
            save.nHeight = height
            save.pImageBuffer = buffer
            save.nBufferSize = buffer_size
            save.enImageType = self.sdk.MV_Image_Bmp
            save.iMethodValue = 1
            ret = self.camera.MV_CC_SaveImageEx3(save)
            image_len = int(save.nImageLen)
            if ret == 0 and image_len > 0:
                path.write_bytes(string_at(save.pImageBuffer, image_len))
            if ret != 0 or image_len <= 0 or not path.is_file() or path.stat().st_size < 1024:
                # 部分旧版MVS运行库对Ex3内存转换支持不完整，回退到英文临时路径，
                # 避免厂商包装器把中文目标路径按ASCII编码。
                temp_name = tempfile.mktemp(prefix="station4_frame_", suffix=".bmp")
                try:
                    image = self.sdk.MV_CC_IMAGE()
                    memset(byref(image), 0, sizeof(image))
                    image.nWidth = width
                    image.nHeight = height
                    image.enPixelType = info.enPixelType
                    image.pImageBuf = frame.pBufAddr
                    image.nImageBufSize = frame_len
                    image.nImageLen = frame_len
                    legacy = self.sdk.MV_CC_SAVE_IMAGE_PARAM()
                    memset(byref(legacy), 0, sizeof(legacy))
                    legacy.enImageType = self.sdk.MV_Image_Bmp
                    legacy.iMethodValue = 1
                    legacy.nQuality = 95
                    legacy_ret = self.camera.MV_CC_SaveImageToFileEx2(image, legacy, temp_name)
                    if legacy_ret != 0:
                        raise MvsCameraError(
                            f"BMP转换失败：Ex3=0x{ret & 0xFFFFFFFF:08x}，旧接口=0x{legacy_ret & 0xFFFFFFFF:08x}；"
                            f"宽={width}，高={height}，像素格式={pixel_type}，帧长={frame_len}"
                        )
                    shutil.move(temp_name, str(path))
                finally:
                    if os.path.exists(temp_name):
                        os.remove(temp_name)
            if not path.is_file() or path.stat().st_size < 1024:
                raise MvsCameraError(f"BMP落盘为空：{path}；宽={width}，高={height}，像素格式={pixel_type}，帧长={frame_len}")
        finally:
            self.camera.MV_CC_FreeImageBuffer(frame)
        return path

    def close(self):
        cam, self.camera = self.camera, None
        self.grabbing = False
        if cam is not None:
            for name in ("MV_CC_StopGrabbing", "MV_CC_CloseDevice", "MV_CC_DestroyHandle"):
                try:
                    getattr(cam, name)()
                except Exception:
                    pass
        if self.initialized:
            try:
                self.sdk.MvCamera.MV_CC_Finalize()
            finally:
                self.initialized = False

