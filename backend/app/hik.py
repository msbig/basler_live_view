"""HIKROBOT MVS adapter. Load the vendor binding only when needed."""
import atexit
import ctypes as ct
import importlib
import os
from pathlib import Path
import sys
import threading
from ipaddress import IPv4Address

import cv2
import numpy as np

_lock = threading.RLock()
_sdk = None


def check(code, operation):
    if code:
        raise RuntimeError(f'MVS {operation} 失败 (0x{code & 0xffffffff:08X})')


def sdk():
    global _sdk
    with _lock:
        if _sdk is None:
            candidates = [
                Path(os.environ['MVS_MVIMPORT']) if os.getenv('MVS_MVIMPORT') else None,
                Path(os.environ.get('MVCAM_COMMON_RUNENV', '')) / 'Samples/Python/MvImport',
                Path(__file__).resolve().parents[2] / 'Python/MvImport',
            ]
            path = next((p for p in candidates if p and (p/'MvCameraControl_class.py').is_file()), None)
            if not path:
                raise ImportError('未找到 MVS Python SDK，请设置 MVS_MVIMPORT')
            sys.path.insert(0, str(path))
            try:
                m = importlib.import_module('MvCameraControl_class')
            finally:
                sys.path.remove(str(path))
            check(m.MvCamera.MV_CC_Initialize(), '初始化')
            atexit.register(m.MvCamera.MV_CC_Finalize)
            _sdk = m
        return _sdk


def decode(buf):
    return bytes(buf).split(b'\0', 1)[0].decode('utf8', 'replace').strip()


def enumerate_hik():
    m = sdk()
    with _lock:
        devices = m.MV_CC_DEVICE_INFO_LIST()
        check(m.MvCamera.MV_CC_EnumDevices(m.MV_GIGE_DEVICE | m.MV_USB_DEVICE, devices), '枚举')
        result = []
        for i in range(devices.nDeviceNum):
            # SDK owns the enumeration buffer until the next enumeration.
            info = m.MV_CC_DEVICE_INFO.from_buffer_copy(devices.pDeviceInfo[i].contents)
            gige = info.nTLayerType == m.MV_GIGE_DEVICE
            props = info.SpecialInfo.stGigEInfo if gige else info.SpecialInfo.stUsb3VInfo
            vendor = decode(props.chManufacturerName).lower()
            model = decode(props.chModelName)
            if 'hik' not in vendor and not model.startswith('MV-'):
                continue
            result.append((dict(serial=decode(props.chSerialNumber), model=model, vendor='HIKROBOT',
                                ip=str(IPv4Address(props.nCurrentIp)) if gige else '',
                                transport='GigE' if gige else 'USB3'), info))
        return result


class Node:
    def __init__(self, device, name):
        self.cam, self.m, self.name = device.cam, device.m, name

    def bounds(self):
        data = self.m.MVCC_INTVALUE_EX()
        check(self.cam.MV_CC_GetIntValueEx(self.name, data), self.name)
        return data

    def GetMin(self): return self.bounds().nMin
    def GetMax(self): return self.bounds().nMax
    def GetInc(self): return self.bounds().nInc

    def GetValue(self, *flags):
        if self.name == 'LUTEnable':
            flag = ct.c_bool()
            check(self.cam.MV_CC_GetBoolValue(self.name, flag), self.name)
            return flag.value
        return self.bounds().nCurValue

    def SetValue(self, value):
        write = self.cam.MV_CC_SetBoolValue if self.name == 'LUTEnable' else self.cam.MV_CC_SetIntValueEx
        check(write(self.name, value), self.name)


class HikCamera:
    def __init__(self, serial):
        self.m = sdk()
        self.cam = self.m.MvCamera()
        self.serial = serial
        self.grabbing = False
        self.LUTIndex = Node(self, 'LUTIndex')
        self.LUTValue = Node(self, 'LUTValue')
        self.LUTEnable = Node(self, 'LUTEnable')

    def __enter__(self):
        for self.device, info in enumerate_hik():
            if self.device['serial'] == self.serial:
                break
        else:
            raise RuntimeError(f'未找到海康相机 {self.serial}')
        check(self.cam.MV_CC_CreateHandle(info), '创建句柄')
        try:
            check(self.cam.MV_CC_OpenDevice(), '打开相机，请确认 MVS 已释放设备')
        except Exception:
            self.cam.MV_CC_DestroyHandle()
            raise
        return self

    def __exit__(self, *args):
        try:
            if self.grabbing:
                self.StopGrabbing()
        finally:
            self.cam.MV_CC_CloseDevice()
            self.cam.MV_CC_DestroyHandle()

    def GetDeviceInfo(self): return self
    def GetModelName(self): return self.device['model']
    def IsGrabbing(self): return self.grabbing

    def StartGrabbing(self):
        check(self.cam.MV_CC_SetGrabStrategy(self.m.MV_GrabStrategy_LatestImagesOnly), '最新帧策略')
        check(self.cam.MV_CC_StartGrabbing(), '开始采集')
        self.grabbing = True

    def StopGrabbing(self):
        check(self.cam.MV_CC_StopGrabbing(), '停止采集')
        self.grabbing = False

    def enum(self, key):
        v = self.m.MVCC_ENUMVALUE()
        if self.cam.MV_CC_GetEnumValue(key, v):
            return None
        entry = self.m.MVCC_ENUMENTRY(nValue=v.nCurValue)
        if self.cam.MV_CC_GetEnumEntrySymbolic(key, entry):
            return str(v.nCurValue)
        return decode(entry.chSymbolic)

    def flag(self, key):
        b = ct.c_bool()
        if not self.cam.MV_CC_GetBoolValue(key, b):
            return b.value

    def number(self, key):
        v = self.m.MVCC_FLOATVALUE()
        if not self.cam.MV_CC_GetFloatValue(key, v):
            return round(v.fCurValue, 3)

    def can_save(self):
        mode = ct.c_int()
        return not self.cam.MV_XML_GetNodeAccessMode('LUTSave', mode) and mode.value in (2, 4)

    def save_lut(self):
        if not self.can_save():
            raise RuntimeError('当前相机无法执行 LUTSave')
        check(self.cam.MV_CC_SetCommandValue('LUTSave'), 'LUTSave')

    def features(self):
        self.device_format = self.enum('PixelFormat') or ''
        return dict(**self.device, width=Node(self,'Width').GetValue(), height=Node(self,'Height').GetValue(),
                    pixel_format=self.device_format, exposure_us=self.number('ExposureTime'),
                    gain_db=self.number('Gain'), trigger_mode=self.enum('TriggerMode'),
                    trigger_selector=self.enum('TriggerSelector'), trigger_source=self.enum('TriggerSource'),
                    startup_set=self.enum('UserSetDefault'), acquisition_mode=self.enum('AcquisitionMode'),
                    lut_bank=self.enum('LUTSelector'), lut_save=self.can_save(), gamma_enabled=self.flag('GammaEnable'))

    def grab(self, should_publish):
        frame = self.m.MV_FRAME_OUT()
        code = self.cam.MV_CC_GetImageBuffer(frame, 300)
        if code == self.m.MV_E_NODATA:
            if not self.cam.MV_CC_IsDeviceConnected():
                raise RuntimeError('海康相机连接已断开')
            return None
        check(code, '取帧')
        try:
            return self.convert(frame) if should_publish() else None
        finally:
            check(self.cam.MV_CC_FreeImageBuffer(frame), '释放帧')

    def convert(self, frame):
        m, f = self.m, frame.stFrameInfo
        w, h = f.nWidth, f.nHeight
        if not frame.pBufAddr or not w or not h:
            raise RuntimeError('MVS 空帧')
        if f.enPixelType in (m.PixelType_Gvsp_Mono8, m.PixelType_Gvsp_BayerRG8) and f.nFrameLen == w*h:
            raw = np.ctypeslib.as_array(frame.pBufAddr, shape=(h,w))
            if f.enPixelType == m.PixelType_Gvsp_Mono8:
                return raw.copy()
            return cv2.cvtColor(raw, cv2.COLOR_BayerRGGB2BGR)
        p = m.MV_CC_PIXEL_CONVERT_PARAM_EX()
        p.nWidth, p.nHeight = w, h
        p.pSrcData, p.nSrcDataLen, p.enSrcPixelType = frame.pBufAddr, f.nFrameLen, f.enPixelType
        mono = self.device_format.startswith('Mono')
        p.enDstPixelType = m.PixelType_Gvsp_Mono8 if mono else m.PixelType_Gvsp_BGR8_Packed
        output = np.empty((h,w) if mono else (h,w,3), dtype=np.uint8)
        p.pDstBuffer = output.ctypes.data_as(ct.POINTER(ct.c_ubyte))
        p.nDstBufferSize = output.nbytes
        check(self.cam.MV_CC_ConvertPixelTypeEx(p), '像素格式转换')
        if p.nDstLen != output.nbytes:
            raise RuntimeError('MVS 转换后的图像长度异常')
        return output
