import numpy as np
import cv2
import pytest
from fastapi.testclient import TestClient
from app.lut import validate_table, camera_table, apply_camera_lut
from test_preview import app, wait_for


def test_validation():
    assert validate_table(list(range(256))).dtype == np.uint8
    for values in (None, [0]*255, [256]*256, [float('nan')]*256):
        with pytest.raises(ValueError):
            validate_table(values)


class Node:
    def __init__(self, lo, hi, step=1, value=0):
        self.lo, self.hi, self.step, self.value = lo, hi, step, value
    def GetMin(self): return self.lo
    def GetMax(self): return self.hi
    def GetInc(self): return self.step
    def SetValue(self,v): self.value = v
    def GetValue(self): return self.value


class TableNode(Node):
    def __init__(self, index, fail=False):
        super().__init__(0,4095)
        self.index, self.table, self.fail = index, {}, fail
    def SetValue(self,v):
        if self.fail and self.index.GetValue() == 8: raise RuntimeError('write failed')
        self.table[self.index.GetValue()] = v
    def GetValue(self, verify=False, ignore_cache=False):
        assert ignore_cache
        return self.table[self.index.GetValue()]


class FakeCamera:
    model = 'acA1920-40gm'
    def GetDeviceInfo(self): return self
    def GetModelName(self): return self.model
    def __init__(self, fail=False):
        self.LUTIndex = Node(0,4088,8)
        self.LUTValue = TableNode(self.LUTIndex,fail)
        self.LUTEnable = Node(0,1,value=True)


def test_12bit_sparse_hardware():
    c = FakeCamera()
    table = validate_table(list(range(255,-1,-1)))
    indices, values, meta = camera_table(c,table)
    assert len(indices)==512 and indices[-1]==4088 and values[-1]==7 and values[0]==4095
    assert apply_camera_lut(c,table)['entries']==512
    assert c.LUTEnable.GetValue() is True
    c = FakeCamera(fail=True)
    with pytest.raises(RuntimeError): apply_camera_lut(c,table)
    assert c.LUTEnable.GetValue() is False


@pytest.mark.parametrize('hi', [4095, 4088])
def test_ace_reports_unit_increment(hi):
    c = FakeCamera()
    c.LUTIndex.hi, c.LUTIndex.step = hi, 1
    meta = apply_camera_lut(c, np.arange(256))
    assert meta['entries'] == 512
    assert list(c.LUTValue.table) == list(range(0, 4096, 8))
    assert list(c.LUTValue.table.values()) == list(range(0, 4096, 8))


def test_hardware_preserves_fractional_samples():
    c = FakeCamera()
    samples = np.linspace(0, 255, 4096)
    samples[8] = 0.75
    apply_camera_lut(c, validate_table(samples, size=4096))
    assert c.LUTValue.table[8] == 12
    assert c.LUTValue.table[4088] == 4088
    samples[8] = np.nan
    with pytest.raises(ValueError):
        validate_table(samples, size=4096)


def test_hik_10bit_input_12bit_output_and_explicit_save():
    from app.camera import CameraService

    class Hik(FakeCamera):
        model = 'MV-CU120-10GC'
        grabbing = True
        saves = 0
        def IsGrabbing(self): return self.grabbing
        def StartGrabbing(self): self.grabbing = True
        def StopGrabbing(self): self.grabbing = False
        def save_lut(self):
            assert not self.grabbing
            self.saves += 1

    c = Hik()
    c.LUTIndex.hi, c.LUTIndex.step = 1023, 1
    service = CameraService()
    service._hardware_supported = True
    service._mark_streaming({'lut_save': True})
    with pytest.raises(RuntimeError):
        service.request_hardware_lut('save')
    service.request_hardware_lut('apply', np.arange(256), np.linspace(0,255,4096))
    service._process_lut_job(c)
    assert c.grabbing and c.saves == 0
    assert len(c.LUTValue.table) == 1024
    assert c.LUTValue.table[0] == 0
    assert c.LUTValue.table[512] == 2050
    assert c.LUTValue.table[1023] == 4095
    assert service.status()['lut']['job']['state'] == 'done'
    service.request_hardware_lut('save')
    service._process_lut_job(c)
    assert c.grabbing and c.saves == 1
    service.request_hardware_lut('disable')
    service._process_lut_job(c)
    assert not c.LUTEnable.GetValue() and c.grabbing
    with pytest.raises(RuntimeError):
        service.request_hardware_lut('save')


def test_dense_camera_still_checks_index_one():
    c = FakeCamera()
    c.model = 'dense'
    c.LUTIndex.hi, c.LUTIndex.step = 4095, 1
    c.LUTValue.GetValue = lambda verify, ignore_cache: 0
    with pytest.raises(RuntimeError, match='index=1, 期望=1, 实际=0'):
        apply_camera_lut(c, np.arange(256))
    assert len(c.LUTValue.table) == 4096
    assert c.LUTEnable.GetValue() is False


def test_live_compare_and_hardware_mode():
    table = list(range(255,-1,-1))
    with TestClient(app) as client:
        client.post('/api/start',json={'serial':'MOCK-001'})
        wait_for(client,'streaming')
        assert client.post('/api/lut/software',json={'values':table,'enabled':True}).status_code==200
        with client.websocket_connect('/ws/preview?compare=1') as ws:
            for _ in range(10):
                ws.send_text('next'); data = ws.receive_bytes()
                if data[0]==1: break
            assert data[0]==1
            pair=cv2.imdecode(np.frombuffer(data[1:],np.uint8),cv2.IMREAD_GRAYSCALE)
            assert pair.shape==(1200,3840)
            a,b=np.split(pair,2,axis=1)
            assert np.abs(a.astype(float)+b-255).mean()<3
        payload = {'action':'apply','values':table,'samples':np.linspace(255,0,4096).tolist()}
        assert client.post('/api/lut/hardware',json={**payload,'samples':[256]*4096}).status_code==400
        assert client.post('/api/lut/hardware',json=payload).status_code==202
        import time
        def job_done():
            for _ in range(100):
                lut=client.get('/api/status').json()['lut']
                if lut['job']['state']=='done': return lut
                time.sleep(.02)
            pytest.fail(str(lut))
        lut=job_done(); assert lut['hardware_enabled'] and not lut['software_enabled']
        assert client.post('/api/lut/software',json={'values':table,'enabled':True}).status_code==400
        with client.websocket_connect('/ws/preview?compare=1') as ws:
            ws.send_text('next'); data=ws.receive_bytes(); assert data[0]==0
            im=cv2.imdecode(np.frombuffer(data[1:],np.uint8),cv2.IMREAD_GRAYSCALE)
            assert im[10,10]>200
        assert client.post('/api/lut/hardware',json={'action':'disable'}).status_code==202
        assert job_done()['hardware_enabled'] is False
        client.post('/api/stop')
