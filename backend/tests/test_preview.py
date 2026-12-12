import os
import time

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

os.environ['CAMERA_MOCK'] = '1'
from app.main import app


def wait_for(client, state):
    for _ in range(100):
        status = client.get('/api/status').json()
        if status['state'] == state:
            return status
        time.sleep(0.03)
    pytest.fail(f'状态未达到 {state}: {status}')


def test_preview_lifecycle():
    with TestClient(app) as client:
        assert client.get('/api/devices').json()[0]['serial'] == 'MOCK-001'
        assert client.post('/api/start', json={'serial': 'MOCK-001'}).status_code == 202
        wait_for(client, 'streaming')
        assert client.post('/api/start', json={'serial': 'MOCK-001'}).status_code == 409
        with client.websocket_connect('/ws/preview') as ws:
            for _ in range(3):
                ws.send_text('next')
                jpeg = ws.receive_bytes()
                image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_GRAYSCALE)
                assert image.shape == (1200, 1920)
        assert client.get('/api/status').json()['received'] >= 3
        assert client.post('/api/stop').json()['state'] == 'idle'
        assert client.post('/api/start', json={'serial': 'invalid'}).status_code == 202
        assert wait_for(client, 'error')['error']
        assert client.post('/api/start', json={'serial': 'MOCK-001'}).status_code == 202
        wait_for(client, 'streaming')
        assert client.post('/api/stop').json()['state'] == 'idle'


def test_two_viewers():
    with TestClient(app) as client:
        client.post('/api/start', json={'serial':'MOCK-001'})
        wait_for(client, 'streaming')
        with client.websocket_connect('/ws/preview') as a, client.websocket_connect('/ws/preview') as b:
            a.send_text('next'); b.send_text('next')
            assert a.receive_bytes().startswith(b'\xff\xd8')
            assert b.receive_bytes().startswith(b'\xff\xd8')
        client.post('/api/stop')
