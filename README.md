# Basler Live View — 工业相机实时显示 + LUT Editor

面向 Basler acA1920-40gm（GigE、单色），默认选择第一台相机，可在 `frontend/.env.local` 中设置 `VITE_CAMERA_SERIAL=你的序列号` 后重启前端或重新构建来指定优先相机，也可选择其他被 pylon 枚举的相机。工程为单相机、本机运行的预览工具。不是逐帧无损采集器。

## 1. Windows 快速启动

建议 Windows 10/11 x64、Python 3.11 x64、Node.js 22 LTS、Basler pylon（安装 GigE 支持）。首次安装 Python/npm 依赖需要网络。

1. 用 pylon Viewer 确认相机可正常采集，确认电脑网卡与相机 IP 同网段。关闭 Viewer（至少关闭对该相机的连接）。
2. 如果希望自由运行预览，在 Viewer 中预先配置连续采集、关闭相关触发，并保存到 UserSet1 / 设置为默认启动配置；如要预览外部触发图像，请保留硬件触发并提供信号。本程序不主动改写这些配置。
3. 双击根目录 `start_backend.bat`，打开后端（第一次安装依赖）。
4. 双击 `start_frontend.bat`，打开前端开发服务器。
5. 浏览器访问 http://127.0.0.1:5173 ，选择相机，点击「连接 / 开始」。
6. 完成后点击「停止 / 断开」，退出两个终端。

API 调试地址：http://127.0.0.1:8000/docs 。

### IDE / 手动运行

后端 PowerShell（从根目录）：

```powershell
cd backend
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe run.py
```

在 PyCharm 或 VS Code 选择 `backend/.venv/Scripts/python.exe` 作为解释器，运行 `backend/run.py`，工作目录为 `backend`。

另开终端：

```powershell
cd frontend
npm install
npm run dev
```

### 无相机模拟模式

双击 `start_mock.bat` 替代 `start_backend.bat`，再运行前端。选择 MOCK-001 后可以看到移动的合成激光线。模拟数据仅用于验证显示链路，不代表真实测量。也可在 `backend/run.py` 中把 `MOCK` 设置为 `True`。

### 构建后单端口运行

```powershell
cd frontend
npm install
npm run build
```

再运行后端（必须在 build 后启动/重启），浏览器访问 http://127.0.0.1:8000 。无需单独启动 Vite。

## 2. 架构

```text
Basler GigE camera
    | pypylon / LatestImageOnly
    v
CameraService (single worker thread)
    | read frame / Mono8 conversion / JPEG encoding
    v
Latest JPEG slot (thread-safe, one frame)
    | WebSocket binary JPEG (client requests next)
    v
React / Canvas

React <-- REST --> FastAPI: enumerate / start / stop / status
```

- 一个采集线程持有相机 SDK 实例，HTTP/WS 不直接操作该实例。连接、停止串行化。
- pypylon 使用 `GrabStrategy_LatestImageOnly`；前端解码完成后才请求下一帧，不使用 Base64。多浏览器共享同一个 JPEG 缓存。
- 除用户主动执行硬件 LUT 操作外，原始相机参数在连接时只读；不会主动写入曝光、增益、ROI、触发或 UserSet。SDK 的 StartGrabbing 可能按其采集流程设置 AcquisitionMode，不能视为所有设备节点绝对零写入。上电参数集由相机管理，打开相机不等同于重新上电。
- 仅预览图转换成 Mono8 并 JPEG 压缩。若相机是 12 bit，预览转换会丢失位深，且 JPEG 有损，不可用于精密激光中心线计算。
- SDK 接收 FPS 是应用实际取到的帧率（包含跳过旧帧的影响），不等于传感器物理采集 FPS；采集失败帧不包含 LatestImageOnly 主动丢弃的帧。编码 FPS 与浏览器 FPS 分别统计。
- WS 异常时网页自动重连；物理相机掉线后释放设备并显示错误，需要重新连接相机。无触发时显示等待状态，而非直接认定相机掉线。

## 3. 目录

```text
backend/
  run.py                  IDE 启动入口
  requirements.txt
  app/
    camera.py             设备枚举、采集线程、预览转换、统计、LUT 命令
    lut.py                LUT 校验及硬件节点映射
    main.py               REST / WebSocket / 静态前端托管
  tests/test_preview.py   模拟相机集成测试
  tests/test_lut.py       LUT 测试
frontend/
  src/main.jsx             React 界面、控制、WebSocket、Canvas
  src/style.css            工业视觉工作台样式
  src/LutEditor.jsx        曲线编辑、直方图、文件导入导出
  vite.config.js           本机开发代理
  package.json
start_backend.bat
start_frontend.bat
start_mock.bat
```

## 4. 配置

在后端启动前设置环境变量（PowerShell 示例）：

```powershell
$env:PREVIEW_FPS = '30'
$env:JPEG_QUALITY = '85'
$env:PREVIEW_MAX_WIDTH = '1920'
```

`PREVIEW_FPS` 为编码帧率目标上限（受采集、编码性能与离散帧时序影响）；`PREVIEW_MAX_WIDTH=0` 表示不缩放；这些只影响网页预览，不改变相机实际采集参数。

## 5. API

| 方法 | 路径 | 功能 |
|---|---|---|
| GET | /api/devices | 枚举设备 |
| GET | /api/status | 状态、帧率、参数 |
| POST | /api/start | `{"serial":"YOUR_SERIAL"}`，异步开始采集 |
| POST | /api/stop | 停止并释放相机 |
| WS | /ws/preview | 发送文本 `next`，返回最新未发送的 JPEG 二进制；等待超时返回文本 `waiting` |

仅绑定 localhost；没有登录、鉴权或多用户控制权限，不能直接暴露到公网。仅启动一个 Uvicorn worker，避免多个进程争抢相机。

## 6. 测试和限制

```powershell
cd backend
.\.venv\Scripts\python.exe -m pip install pytest httpx
.\.venv\Scripts\python.exe -m pytest -q tests
```

本版在 Linux 环境运行 5 项后端测试，包含原有采集生命周期、多客户端，以及 LUT 数据验证、模拟 12-bit/512 项硬件节点写入/回读和失败禁用、模拟实时同帧反色对比及硬件模式切换。未连接真实 Basler 硬件，未测试 Windows/GigE 驱动；构建环境没有 React/Vite 离线依赖，未完成前端 npm build 和浏览器端验证。请在本地安装依赖后构建和验收。

常见问题：
- 枚举不到相机：先在 pylon Viewer 检查 GigE 网卡、IP、防火墙、供电。
- 相机打开失败：关闭 Viewer、其他采集进程；检查网络与 SDK。
- 已连接但没有图像：确认 TriggerMode、TriggerSelector、TriggerSource，若外部触发则提供信号；查看 Viewer 是否正常出图。
- 预览帧率低：检查 GigE 丢包、网卡速度；尝试降低 PREVIEW_MAX_WIDTH/JPEG_QUALITY。不要随意修改扫描用触发/ROI 配置。

后续用于 3D 激光轮廓重建时，应新增独立的原始帧处理路径，在 JPEG 编码之前取得原始像素及硬件时间戳，并采用适合逐帧处理的采集策略和编码器同步；不能从网页预览 JPEG 反算高精度激光中心线。

官方参考：
- https://docs.baslerweb.com/pypylon-image-acquisition
- https://github.com/basler/pypylon
- https://docs.baslerweb.com/user-sets


## 7. LUT Editor 使用说明（新增）

### 软件实时预览（推荐先试）

1. 连接相机，确认硬件 LUT 已关闭（如果原先开启，明确点击「关闭硬件 LUT」）。
2. 勾选「软件 LUT 实时对比」。左侧为相机输出的预览，右侧为同一帧应用 LUT 后的预览。
3. 双击曲线图区添加控制点，拖动控制点，或用 X/Y 输入框精调；端点 X 固定，Y 可调。可删除中间点。默认使用平滑 PCHIP 插值，保留控制点和局部极值，也可切换到分段线性。只有两个点时两种模式相同，输入与输出均为归一化 0–255。
4. 重置（恒等映射）、暗部增强、S 曲线、反色为预设；Gamma 滑块生成近似幂函数控制点。曲线修改自动发送到后端（70 ms 防抖），在下一批预览帧中生效；不写相机。
5. 直方图取自当前预览帧（每 4 行/列抽样），纵轴为 log(1+count)，灰色是输入，蓝色是软件映射后。硬件 LUT 开启时仅显示相机输出直方图。
6. JSON 导出保存控制点和插值模式，可重复编辑。旧版 JSON 和 CSV 默认按分段线性导入，保持原有映射；CSV 导出 256 行归一化 `Index,Value`，可导回本工具（不是 pylon Viewer 原生文件）。

### 真正写入相机 LUT

点击「写入并启用」并确认。采集线程暂停抓图，从曲线的 4096 个浮点采样中按相机有效索引取值，缩放到硬件输出范围后取整，逐项写入并回读验证，启用 LUT 后恢复采集。写入过程可能需要数秒或更久（GigE 节点访问和回读耗时）。硬件启用后自动停止软件映射，仅显示真实相机输出，避免双重映射。点击「关闭硬件 LUT」关闭映射，但**不会恢复之前的 LUT 表**。

acA1920-40gm 官方规格为 512 LUT 条目，12-bit 范围下索引步长为 8；该型号即使报告步长 1，也只写入并验证 0、8、…、4088。硬件使用高位深进行映射，软件预览在 Mono8 转换后、JPEG 编码前计算，所以两者并非逐像素完全相同。

重要：写入会覆盖设备当前 LUT 表，不做原 LUT 自动备份、不自动加载/保存 UserSet。写入失败时程序尝试禁用不完整 LUT 并报告错误，若禁用也失败请在 Viewer 检查相机状态。仅在自由运行或允许中断的触发测试中写入；外部触发期间停采可能丢帧。断电后的保留由相机型号/固件决定，不保证持久化。

### 新增 API

| 方法 | 路径 | 参数/说明 |
|---|---|---|
| POST | /api/lut/software | `{"values":[256 个 0–255 数值],"enabled":true}` |
| POST | /api/lut/hardware | `{"action":"apply","values":[...]}` （可选 `samples` 为 4096 个 0–255 浮点值，省略时按原 256 项表线性插值）或 `{"action":"disable"}`，202 表示任务已接收，不代表写入完成 |
| GET | /api/status | `lut` 对象包含硬件状态、软件状态、任务状态、节点范围及直方图 |
| WS | /ws/preview?compare=1 | 原拉取协议，二进制首字节 1 表示后续 JPEG 为左右拼接同帧，0 为单幅；原 `/ws/preview` 仍返回普通 JPEG |

官方 LUT 文档：https://docs.baslerweb.com/lut
