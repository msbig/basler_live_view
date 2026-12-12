"""Normalized editable LUT and camera-node adapter (owner thread only)."""
import numpy as np


def validate_table(values, size=256):
    arr = np.asarray(values, dtype=float)
    if arr.shape != (size,) or not np.isfinite(arr).all() or (arr < 0).any() or (arr > 255).any():
        raise ValueError(f'LUT 必须包含 {size} 个 0–255 数值')
    return np.rint(arr).astype(np.uint8) if size == 256 else arr


def camera_table(camera, table):
    index, value = camera.LUTIndex, camera.LUTValue
    lo, hi, step = index.GetMin(), index.GetMax(), index.GetInc()
    vmin, vmax = value.GetMin(), value.GetMax()
    if step <= 0 or vmax <= vmin or hi < lo:
        raise RuntimeError('相机 LUT 范围无效')
    # https://docs.baslerweb.com/lut — only 512 programmable points on this ace.
    # The acA1920-40gm reports 0..4095 with Inc=1 even for interpolated positions.
    sparse = (camera.GetDeviceInfo().GetModelName() == 'acA1920-40gm'
            and lo == 0 and hi in (4088, 4095) and step in (1, 8))
    if sparse:
        step = 8
    indices = range(lo, hi + 1, step)
    if not 2 <= len(indices) <= 4096:
        raise RuntimeError('不支持的 LUT 容量')
    indices = list(indices)
    # MVS can expose a 10-bit index and 12-bit output. Scale independently.
    span = 4095 if sparse else hi-lo
    x = np.clip((np.asarray(indices) - lo) / span * (len(table)-1), 0, len(table)-1)
    values = np.rint(vmin + np.interp(x, np.arange(len(table)), table) / 255 * (vmax-vmin)).astype(int)
    return indices, values.tolist(), {'entries': len(indices), 'index_min': lo, 'index_max': hi, 'index_step': step, 'value_min': vmin, 'value_max': vmax}


def apply_camera_lut(camera, table):
    """Write and read back each entry; on error disable potentially partial LUT.

    Does not explicitly execute LUTSave. Call only when acquisition is stopped.
    """
    indices, values, meta = camera_table(camera, table)
    camera.LUTEnable.SetValue(False)
    try:
        for i, v in zip(indices, values):
            camera.LUTIndex.SetValue(i)
            camera.LUTValue.SetValue(v)
        for i, v in zip(indices, values):
            camera.LUTIndex.SetValue(i)
            actual = camera.LUTValue.GetValue(False, True)  # IgnoreCache
            if actual != v:
                raise RuntimeError(
                    f'LUT 回读不一致: index={i}, 期望={v}, 实际={actual}, '
                    f'型号={camera.GetDeviceInfo().GetModelName()}, 步长={meta["index_step"]}, '
                    f'表项数={meta["entries"]}'
                )
        camera.LUTEnable.SetValue(True)
        if not camera.LUTEnable.GetValue():
            raise RuntimeError('LUTEnable 回读失败')
    except Exception:
        try:
            camera.LUTEnable.SetValue(False)
        except Exception as exc:
            raise RuntimeError(f'LUT 写入失败且无法确认已禁用: {exc}') from exc
        raise
    return meta
