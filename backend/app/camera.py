"""Single owner of the camera SDK; preview frames are disposable."""
from __future__ import annotations

import logging
import threading
from . import hik
import time
from collections import deque
from typing import Any

import cv2
import numpy as np

from .lut import validate_table, apply_camera_lut


def get_pylon():
    from pypylon import pylon
    return pylon


def list_devices(mock: bool = False) -> list[dict]:
    if mock:
        return [{"serial": "MOCK-001", "model": "模拟单色相机", "ip": ""}]
    devices, errors = [], []
    try:
        for info in get_pylon().TlFactory.GetInstance().EnumerateDevices():
            if 'basler' not in info.GetVendorName().lower():
                continue
            ip = info.GetIpAddress() if hasattr(info, "GetIpAddress") else ""
            devices.append(dict(serial=info.GetSerialNumber(), model=info.GetModelName(), ip=ip, vendor='Basler'))
    except Exception as exc:
        errors.append(f'pylon: {exc}')
    try:
        devices.extend(device for device, _ in hik.enumerate_hik())
    except Exception as exc:
        errors.append(f'MVS: {exc}')
    if errors:
        logging.warning(' / '.join(errors))
        if not devices:
            raise RuntimeError(' / '.join(errors))
    return devices


def read_feature(camera, *names):
    for name in names:
        try:
            return getattr(camera, name).GetValue()
        except Exception:
            continue
    return None


def fps(samples: deque) -> float:
    if len(samples) < 2 or time.monotonic() - samples[-1] > 2:
        return 0.0
    return round((len(samples) - 1) / max(samples[-1] - samples[0], 1e-6), 1)


class CameraService:
    def __init__(self, mock=False, preview_fps=30, jpeg_quality=85, max_width=1920):
        self.mock = mock
        self.preview_fps = max(1, preview_fps)
        self.jpeg_quality = max(1, min(100, jpeg_quality))
        self.max_width = max_width
        self._lock = threading.RLock()
        self._lifecycle_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._state = "idle"
        self._error = ""
        self._serial = ""
        self._features: dict[str, Any] = {}
        self._frame: bytes | None = None
        self._compare_frame = None
        self._lut_table = np.arange(256, dtype=np.uint8)
        self._software_lut = False
        self._hardware_enabled = None
        self._hardware_supported = False
        self._lut_job = None
        self._lut_result = {"state": "idle", "message": ""}
        self._lut_meta = {}
        self._histogram = []
        self._histogram_after = []
        self._sequence = 0  # monotonic across reconnections
        self._received = 0
        self._failed = 0
        self._acquisition_times = deque(maxlen=60)
        self._preview_times = deque(maxlen=60)
        self._last_frame: float | None = None
        self._started = 0.0
        self._next_preview = 0.0

    def start(self, serial: str, vendor=None):
        with self._lifecycle_lock:
            self._start(serial, vendor)

    def _start(self, serial: str, vendor):
        with self._lock:
            if self._thread and self._thread.is_alive():
                raise RuntimeError("已有采集任务，请先停止并等待释放相机")
            self._stop.clear()
            self._state = "connecting"
            self._error = ""
            self._serial = serial
            self._vendor = vendor
            self._software_lut = False
            self._features = {}
            self._frame = None
            self._compare_frame = None
            self._hardware_enabled = None
            self._hardware_supported = False
            self._lut_meta = {}
            self._lut_job = None
            self._lut_result = {"state": "idle", "message": ""}
            self._histogram = []
            self._histogram_after = []
            self._received = self._failed = 0
            self._acquisition_times.clear()
            self._preview_times.clear()
            self._last_frame = None
            self._started = time.monotonic()
            self._next_preview = 0.0
            self._thread = threading.Thread(target=self._run, name="camera-owner", daemon=True)
            self._thread.start()

    def stop(self):
        with self._lifecycle_lock:
            self._stop_camera()

    def _stop_camera(self):
        with self._lock:
            thread = self._thread
            if thread and thread.is_alive():
                self._state = "stopping"
            self._stop.set()
        if thread:
            thread.join(timeout=5)
        with self._lock:
            if thread and thread.is_alive():
                raise RuntimeError("相机仍在释放中，请稍后重试")
            self._state = "idle"
            self._frame = None
            self._last_frame = None
            self._error = ""

    def status(self):
        with self._lock:
            age = None if self._last_frame is None else round(time.monotonic() - self._last_frame, 2)
            waiting = self._state == "streaming" and (age if age is not None else time.monotonic() - self._started) > 2
            return {"state": self._state, "serial": self._serial, "error": self._error,
                    "mock": self.mock, "features": dict(self._features),
                    "lut": {"software_enabled": self._software_lut, "hardware_enabled": self._hardware_enabled,
                            "hardware_supported": self._hardware_supported, "job": dict(self._lut_result),
                            "meta": dict(self._lut_meta), "histogram": self._histogram,
                            "histogram_after": self._histogram_after},
                    "received": self._received, "failed": self._failed,
                    "acquisition_fps": fps(self._acquisition_times) if self._state == "streaming" else 0,
                    "preview_fps": fps(self._preview_times) if self._state == "streaming" else 0,
                    "frame_age_s": age, "waiting_for_frame": waiting}

    def set_software_lut(self, values, enabled):
        table = validate_table(values)
        with self._lock:
            if self._lut_result['state'] == 'running':
                raise RuntimeError('硬件 LUT 正在配置')
            if enabled and self._hardware_enabled is not False and self._state == 'streaming':
                raise RuntimeError('请先确认并关闭相机硬件 LUT，避免重复映射')
            self._lut_table = table
            self._software_lut = bool(enabled)

    def request_hardware_lut(self, action, values=None, samples=None):
        table = validate_table(values) if action == 'apply' else None
        if action == 'apply' and samples is not None:
            precise = validate_table(samples, size=4096)
            if not self.mock:
                table = precise
        with self._lock:
            if self._state != 'streaming' or not self._hardware_supported:
                raise RuntimeError('请先连接支持 LUT 的相机')
            if self._lut_result['state'] == 'running':
                raise RuntimeError('已有 LUT 操作正在执行')
            if action == 'save' and not self._features.get('lut_save'):
                raise RuntimeError('当前设备不支持独立 LUTSave')
            if action == 'save' and (not self._hardware_enabled or not self._lut_meta):
                raise RuntimeError('请先写入并验证当前 LUT')
            if action == 'apply':
                self._lut_meta = {}
            if action == 'apply' and self._features.get('gamma_enabled'):
                raise RuntimeError('请先在 MVS 中关闭 Gamma，再写入 LUT')
            self._lut_job = (action, table)
            self._lut_result = {'state': 'running', 'message': '正在配置相机 LUT'}

    def _process_lut_job(self, camera=None, pylon=None):
        with self._lock:
            job = self._lut_job
            self._lut_job = None
            if job is None:
                return
            self._frame = self._compare_frame = None
        action, table = job
        meta = None
        try:
            if camera is None:
                self._mock_hw_table = table if action == 'apply' else None
                meta = {'entries': 256, 'index_min': 0, 'index_max': 255, 'index_step': 1, 'value_max': 255}
            else:
                camera.StopGrabbing()
                if action == 'save':
                    camera.save_lut()
                elif action == 'apply':
                    meta = apply_camera_lut(camera, table)
                else:
                    camera.LUTEnable.SetValue(False)
                    if camera.LUTEnable.GetValue():
                        raise RuntimeError('LUTEnable 未关闭')
            result = {'state': 'done', 'message': {'apply':'硬件 LUT 已写入并启用', 'disable':'硬件 LUT 已关闭',
                                                    'save':'已执行 LUTSave，未修改上电参数集'}[action]}
        except Exception as exc:
            result = {'state': 'error', 'message': str(exc) + ('；写入可能不完整，请检查相机 LUT' if action == 'apply' else '')}
        finally:
            enabled = (self._mock_hw_table is not None) if camera is None else read_feature(camera, 'LUTEnable')
            with self._lock:
                self._hardware_enabled = enabled
                if enabled is not False:
                    self._software_lut = False
                if meta is not None:
                    self._lut_meta = meta
                self._lut_result = result
                self._next_preview = 0.0
            if camera is not None and not self._stop.is_set() and not camera.IsGrabbing():
                if pylon is None:
                    camera.StartGrabbing()
                else:
                    camera.StartGrabbing(pylon.GrabStrategy_LatestImageOnly)

    def latest(self, after: int, compare=False):
        with self._lock:
            if self._state == "streaming" and self._frame is not None and self._sequence > after:
                return self._sequence, self._compare_frame if compare and self._compare_frame is not None else self._frame, bool(compare and self._compare_frame is not None)
            return None

    def _run(self):
        try:
            if self.mock:
                self._run_mock()
            else:
                if not self._vendor:
                    self._vendor = next((d['vendor'] for d in list_devices() if d['serial'] == self._serial), None)
                if self._vendor == 'HIKROBOT':
                    self._run_hik()
                else:
                    self._run_hardware()
        except Exception as exc:
            with self._lock:
                self._state = "error"
                self._error = f"{type(exc).__name__}: {exc}"
                self._frame = None
        finally:
            with self._lock:
                if self._state != "error":
                    self._state = "idle"
                self._frame = None

    def _mark_streaming(self, features):
        with self._lock:
            self._features = features
            self._started = time.monotonic()
            if not self._stop.is_set():
                self._state = "streaming"

    def _record_frame(self, now: float) -> bool:
        with self._lock:
            self._received += 1
            self._acquisition_times.append(now)
            self._last_frame = now
            if now < self._next_preview - 0.001:
                return False
            interval = 1 / self.preview_fps
            self._next_preview = max(self._next_preview + interval, now)
            if self._next_preview <= now:
                self._next_preview = now + interval
            return True

    def _publish(self, image: np.ndarray):
        with self._lock:
            software = self._software_lut and self._hardware_enabled is False
            table = self._lut_table
        # Apply to each channel before resizing. Histogram shows luminance.
        mapped = cv2.LUT(image, table) if software else image
        sample = image[::4, ::4]
        def histogram(pixels):
            if pixels.ndim == 3:
                pixels = cv2.cvtColor(pixels, cv2.COLOR_BGR2GRAY)
            return np.bincount(pixels.ravel(), minlength=256)
        hist = histogram(sample)
        after = histogram(mapped[::4, ::4]) if software else hist
        if self.max_width > 0 and image.shape[1] > self.max_width:
            size = (self.max_width, round(image.shape[0] * self.max_width / image.shape[1]))
            image = cv2.resize(image, size, interpolation=cv2.INTER_AREA)
            mapped = cv2.resize(mapped, size, interpolation=cv2.INTER_AREA) if software else image
        opts = [cv2.IMWRITE_JPEG_QUALITY, self.jpeg_quality]
        ok, encoded = cv2.imencode('.jpg', image, opts)
        if not ok:
            return
        # Paired JPEG contains both halves from the same source frame.
        # The ordinary preview endpoint stays compatible with the original project.
        pair = None
        if software:
            ok, encoded_pair = cv2.imencode('.jpg', np.hstack((image, mapped)), opts)
            if ok:
                pair = encoded_pair.tobytes()
        with self._lock:
            self._sequence += 1
            self._frame = encoded.tobytes()
            self._compare_frame = pair
            self._histogram = hist.tolist()
            self._histogram_after = after.tolist()
            self._preview_times.append(time.monotonic())

    def _run_hik(self):
        with hik.HikCamera(self._serial) as camera:
            features = camera.features()
            try:
                features.update(lut_index_max=camera.LUTIndex.GetMax(), lut_value_max=camera.LUTValue.GetMax())
            except RuntimeError:
                pass  # Some cameras expose the table only when enabled.
            with self._lock:
                self._hardware_enabled = camera.flag('LUTEnable')
                self._hardware_supported = self._hardware_enabled is not None
            if self._stop.is_set():
                return
            camera.StartGrabbing()
            self._mark_streaming(features)
            while not self._stop.is_set():
                self._process_lut_job(camera)
                if self._stop.is_set():
                    break
                frame = camera.grab(lambda: self._record_frame(time.monotonic()))
                if frame is not None:
                    self._publish(frame)

    def _run_hardware(self):
        pylon = get_pylon()
        factory = pylon.TlFactory.GetInstance()
        info = next((d for d in factory.EnumerateDevices() if d.GetSerialNumber() == self._serial and "basler" in d.GetVendorName().lower()), None)
        if info is None:
            raise RuntimeError(f"未发现序列号 {self._serial} 的相机")
        camera = pylon.InstantCamera(factory.CreateDevice(info))
        try:
            camera.Open()
            if self._stop.is_set():
                return
            features = {
                "vendor": "Basler", "model": info.GetModelName(), "width": read_feature(camera, "Width"),
                "height": read_feature(camera, "Height"), "pixel_format": read_feature(camera, "PixelFormat"),
                "exposure_us": read_feature(camera, "ExposureTime", "ExposureTimeAbs"),
                "gain_db": read_feature(camera, "Gain", "GainAbs"), "gain_raw": read_feature(camera, "GainRaw"),
                "trigger_mode": read_feature(camera, "TriggerMode"), "trigger_selector": read_feature(camera, "TriggerSelector"),
                "trigger_source": read_feature(camera, "TriggerSource"),
                "startup_set": read_feature(camera, "UserSetDefault", "UserSetDefaultSelector"),
                "acquisition_mode": read_feature(camera, "AcquisitionMode"),
            }
            with self._lock:
                self._hardware_enabled = read_feature(camera, 'LUTEnable')
                self._hardware_supported = self._hardware_enabled is not None
                if self._hardware_enabled is not False:
                    self._software_lut = False
            # No UserSetLoad/Save, exposure/ROI/trigger writes.
            converter = pylon.ImageFormatConverter()
            converter.OutputPixelFormat = pylon.PixelType_Mono8
            converter.OutputBitAlignment = pylon.OutputBitAlignment_MsbAligned
            camera.StartGrabbing(pylon.GrabStrategy_LatestImageOnly)
            self._mark_streaming(features)
            while not self._stop.is_set():
                self._process_lut_job(camera, pylon)
                if self._stop.is_set():
                    break
                if camera.IsCameraDeviceRemoved():
                    raise RuntimeError("相机连接已断开，请检查网线和供电")
                if not camera.IsGrabbing():
                    raise RuntimeError("相机采集已结束，请检查 Acquisition Mode")
                result = camera.RetrieveResult(200, pylon.TimeoutHandling_Return)
                if result is None or not result.IsValid():
                    continue  # External trigger may legitimately be absent.
                try:
                    if not result.GrabSucceeded():
                        with self._lock:
                            self._failed += 1
                        continue
                    if self._record_frame(time.monotonic()):
                        # Copy before returning SDK buffers; original camera format is unchanged.
                        frame = converter.Convert(result).GetArray().copy()
                        self._publish(frame)
                finally:
                    result.Release()
        finally:
            try:
                if camera.IsGrabbing():
                    camera.StopGrabbing()
            finally:
                if camera.IsOpen():
                    camera.Close()

    def _run_mock(self):
        if self._serial != "MOCK-001":
            raise RuntimeError("模拟相机序列号应为 MOCK-001")
        self._mock_hw_table = None
        with self._lock:
            self._hardware_enabled = False
            self._hardware_supported = True
        w, h = 1920, 1200
        self._mark_streaming({"model": "模拟单色相机", "width": w, "height": h,
                             "pixel_format": "Mono8", "exposure_us": 1000, "trigger_mode": "Off", "startup_set": "UserSet1"})
        base = np.full((h, w), 24, dtype=np.uint8)
        for x in range(0, w, 80):
            cv2.line(base, (x, 0), (x, h), 48, 1)
        for y in range(0, h, 80):
            cv2.line(base, (0, y), (w, y), 48, 1)
        for i, level in enumerate(range(0, 256, 16)):
            cv2.rectangle(base, (40+i*100, 900), (130+i*100, 1060), level, -1)
        x = np.arange(w)
        period = 1 / 40
        deadline = time.monotonic()
        while not self._stop.is_set():
            self._process_lut_job()
            now = time.monotonic()
            if self._record_frame(now):
                image = base.copy()
                y = (h / 2 + 95 * np.sin(x / 220 + now * 2)).astype(np.int32)
                pts = np.column_stack((x, y)).astype(np.int32)
                cv2.polylines(image, [pts], False, 235, 4, cv2.LINE_AA)
                cv2.putText(image, "MOCK / NOT REAL CAMERA", (48, 76), cv2.FONT_HERSHEY_SIMPLEX, 1.6, 200, 3)
                if self._mock_hw_table is not None:
                    image = cv2.LUT(image, self._mock_hw_table)
                self._publish(image)
            deadline = max(deadline + period, time.monotonic())
            self._stop.wait(max(0, deadline - time.monotonic()))
