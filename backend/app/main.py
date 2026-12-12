import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from typing import Literal

from .camera import CameraService, list_devices

service = CameraService(
    mock=os.getenv("CAMERA_MOCK", "0") == "1",
    preview_fps=float(os.getenv("PREVIEW_FPS", "30")),
    jpeg_quality=int(os.getenv("JPEG_QUALITY", "85")),
    max_width=int(os.getenv("PREVIEW_MAX_WIDTH", "1920")),
)


@asynccontextmanager
async def lifespan(app):
    yield
    await asyncio.to_thread(service.stop)


app = FastAPI(title="Basler Live View", lifespan=lifespan)


class StartRequest(BaseModel):
    serial: str
    vendor: Literal["Basler", "HIKROBOT"] | None = None


@app.get("/api/devices")
def devices():
    try:
        return list_devices(service.mock)
    except Exception as exc:
        raise HTTPException(503, f"枚举相机失败: {exc}") from exc


@app.get("/api/status")
def status():
    return service.status()


@app.post("/api/start", status_code=202)
def start(request: StartRequest):
    try:
        service.start(request.serial, request.vendor)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    return service.status()


@app.post("/api/stop")
def stop():
    try:
        service.stop()
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    return service.status()


class SoftwareLutRequest(BaseModel):
    values: list[float] = Field(min_length=256, max_length=256)
    enabled: bool


class HardwareLutRequest(BaseModel):
    samples: list[float] | None = Field(default=None, min_length=4096, max_length=4096)
    action: Literal['apply', 'disable', 'save']
    values: list[float] | None = Field(default=None, min_length=256, max_length=256)


@app.post('/api/lut/software')
def software_lut(request: SoftwareLutRequest):
    try:
        service.set_software_lut(request.values, request.enabled)
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(400, str(exc)) from exc
    return service.status()


@app.post('/api/lut/hardware', status_code=202)
def hardware_lut(request: HardwareLutRequest):
    try:
        service.request_hardware_lut(request.action, request.values, request.samples)
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(400, str(exc)) from exc
    return service.status()


@app.websocket("/ws/preview")
async def preview(ws: WebSocket):
    await ws.accept()
    last = -1
    compare = ws.query_params.get("compare") == "1"
    try:
        while True:
            command = await ws.receive_text()
            if command != "next":
                await ws.close(code=1008)
                return
            # Client pulls only after decoding previous frame, avoiding stale queues.
            for _ in range(100):
                frame = service.latest(last, compare=compare)
                if frame is not None:
                    last, jpeg, paired = frame
                    await ws.send_bytes((bytes([int(paired)]) + jpeg) if compare else jpeg)
                    break
                await asyncio.sleep(0.01)
            else:
                await ws.send_text("waiting")
    except (WebSocketDisconnect, RuntimeError):
        pass


frontend = Path(__file__).resolve().parents[2] / "frontend" / "dist"
if frontend.is_dir():
    app.mount("/", StaticFiles(directory=frontend, html=True), name="frontend")
