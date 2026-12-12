import React, { useEffect, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import './style.css';
import LutEditor from './LutEditor.jsx';

async function api(path, body) {
  const response = await fetch(`/api/${path}`, body === undefined ? {} : {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(data.detail || `HTTP ${response.status}`);
  }
  return response.json();
}
const stateNames = {idle:'未连接', connecting:'连接中', streaming:'正在采集', stopping:'释放中', error:'相机异常'};
const preferredSerial = import.meta.env.VITE_CAMERA_SERIAL?.trim();

function App() {
  const [devices, setDevices] = useState([]);
  const [serial, setSerial] = useState('');
  const [status, setStatus] = useState({state:'idle', features:{}});
  const [error, setError] = useState('');
  const [backendOnline, setBackendOnline] = useState(false);
  const [busy, setBusy] = useState(false);
  const [wsState, setWsState] = useState('未连接');
  const [displayFps, setDisplayFps] = useState(0);
  const [hasFrame, setHasFrame] = useState(false);
  const canvasRef = useRef(null);
  const afterRef = useRef(null);
  const [paired, setPaired] = useState(false);
  const active = ['connecting','streaming','stopping'].includes(status.state);

  async function refreshDevices() {
    try {
      const items = await api('devices');
      setDevices(items);
      setSerial(old => items.some(d => d.serial === old) ? old : (items.find(d => d.serial === preferredSerial)?.serial || items[0]?.serial || ''));
      setError('');
    } catch (e) { setError(e.message); }
  }
  useEffect(() => {
    refreshDevices();
    let disposed = false, timer;
    async function poll() {
      try { const s = await api('status'); if (!disposed) { setStatus(s); setBackendOnline(true); } }
      catch { if (!disposed) setBackendOnline(false); }
      finally { if (!disposed) timer = setTimeout(poll, 600); }
    }
    poll();
    return () => { disposed = true; clearTimeout(timer); };
  }, []);

  useEffect(() => {
    if (status.state !== 'streaming' || !backendOnline) {
      setHasFrame(false); setPaired(false); setDisplayFps(0); setWsState('未连接');
      const c = canvasRef.current; c?.getContext('2d').clearRect(0,0,c.width,c.height);
      return;
    }
    let disposed = false, socket, retry, frames = 0;
    const meter = setInterval(() => { setDisplayFps(frames); frames = 0; }, 1000);
    function connect() {
      if (disposed) return;
      const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
      socket = new WebSocket(`${protocol}//${location.host}/ws/preview?compare=1`);
      socket.binaryType = 'arraybuffer';
      setWsState('连接中');
      socket.onopen = () => { if (!disposed) { setWsState('已连接'); socket.send('next'); } };
      socket.onmessage = async event => {
        try {
          if (typeof event.data !== 'string') {
            const compare = new Uint8Array(event.data,0,1)[0] === 1;
            const bitmap = await createImageBitmap(new Blob([event.data.slice(1)], {type:'image/jpeg'}));
            try {
              if (!disposed) {
                const canvas = canvasRef.current;
                const width = compare ? bitmap.width/2 : bitmap.width;
                if (canvas.width !== width || canvas.height !== bitmap.height) { canvas.width = width; canvas.height = bitmap.height; }
                canvas.getContext('2d').drawImage(bitmap, 0,0,width,bitmap.height,0,0,width,bitmap.height);
                if (compare) {
                  const c=afterRef.current;
                  if(c.width!==width||c.height!==bitmap.height){c.width=width;c.height=bitmap.height;}
                  c.getContext('2d').drawImage(bitmap,width,0,width,bitmap.height,0,0,width,bitmap.height);
                }
                setPaired(compare);
                frames++; setHasFrame(true);
              }
            } finally { bitmap.close(); }
          }
        } catch (e) { if (!disposed) setError(`图像解码失败: ${e.message}`); }
        finally { if (!disposed && socket.readyState === WebSocket.OPEN) socket.send('next'); }
      };
      socket.onerror = () => socket.close();
      socket.onclose = () => { if (!disposed) { setWsState('重连中'); setHasFrame(false); setPaired(false); retry = setTimeout(connect, 1000); } };
    }
    connect();
    return () => { disposed = true; clearInterval(meter); clearTimeout(retry); socket?.close(); };
  }, [status.state, status.serial, backendOnline]);

  async function command(name) {
    setBusy(true); setError('');
    try { setStatus(await api(name, name === 'start' ? {serial, vendor:devices.find(d=>d.serial===serial)?.vendor} : {})); }
    catch (e) { setError(e.message); }
    finally { setBusy(false); }
  }
  const f = status.features || {};
  const value = v => v == null ? '—' : String(v);
  const stale = status.waiting_for_frame;
  return <main>
    <header><div><div className="eyebrow">MACHINE VISION / LIVE ACQUISITION</div><h1>工业相机实时预览</h1><p>Basler / 海康机器人 · 单相机采集工作台</p></div><div className="connection"><span className={`dot ${backendOnline ? 'online':''}`}/>{backendOnline?'后端在线':'后端离线'}</div></header>
    <section className="toolbar"><label>相机<select value={serial} onChange={e=>setSerial(e.target.value)} disabled={active || busy}><option value="">请选择相机</option>{devices.map(d=><option key={d.serial} value={d.serial}>{d.vendor ? d.vendor+' · ':''}{d.model} / {d.serial}{d.ip ? ` / ${d.ip}`:''}</option>)}</select></label><button onClick={refreshDevices} disabled={active || busy}>刷新设备</button><button className="primary" disabled={!serial || active || busy || !backendOnline} onClick={()=>command('start')}>连接 / 开始</button><button disabled={!active || busy} onClick={()=>command('stop')}>停止 / 断开</button></section>
    {(error || status.error) && <div role="alert" className="notice error">{error || status.error}</div>}
    {status.mock && <div className="notice">模拟模式：当前图像不是实际相机数据。</div>}
    {stale && <div className="notice">暂未收到新图像，请检查触发信号、网络和相机采集模式。画面可能已过期。</div>}
    <div className="layout"><section className="viewer panel"><div className="panelhead"><span>实时图像</span><span className="muted">{stateNames[status.state] || status.state} · WS {wsState}</span></div>
    <div className={`image-panes ${paired?'paired':''}`}>
      <div><div className="image-label">{paired?'输入 · 相机输出':status.lut?.hardware_enabled?'相机输出 · 硬件 LUT':'相机输出'}</div><div className="viewport"><canvas ref={canvasRef} className={hasFrame?'':'hidden'}/>{!hasFrame && <div className="placeholder">{status.state==='streaming'?'等待相机图像…':'选择相机并开始采集'}</div>}{hasFrame && (stale||status.lut?.job?.state==='running') && <div className="stale">非实时 / 等待新帧</div>}</div></div>
      <div hidden={!paired}><div className="image-label">输出 · 软件 LUT</div><div className="viewport"><canvas ref={afterRef}/></div></div>
    </div><div className="panelhead bottom"><span>原始尺寸：{f.width && f.height ? `${f.width} × ${f.height}`:'—'}</span><span>预览：{f.vendor==='HIKROBOT' && !f.pixel_format?.startsWith('Mono')?'彩色':'Mono8'} / JPEG {paired?'· 同帧对比':''}</span></div></section>
    <aside><LutEditor api={api} status={status} online={backendOnline}/><section className="panel stats"><div className="panelhead">采集统计</div><div className="statgrid">{[['SDK 接收 FPS',status.acquisition_fps],['编码 FPS',status.preview_fps],['浏览器显示 FPS',displayFps],['累计接收帧',status.received],['采集失败帧',status.failed],['距最近接收 / s',status.frame_age_s]].map(([label,v])=><div key={label}><small>{label}</small><strong>{value(v)}</strong></div>)}</div></section><section className="panel features"><div className="panelhead">相机参数（连接时读取）</div><dl>{[['品牌',f.vendor],['型号',f.model],['序列号',status.serial],['像素格式',f.pixel_format],['曝光 / μs',f.exposure_us],['增益 / dB',f.gain_db],['GainRaw',f.gain_raw],['触发选择',f.trigger_selector],['触发模式',f.trigger_mode],['触发源',f.trigger_source],['启动参数集',f.startup_set],['采集模式',f.acquisition_mode]].map(([label,v])=><div key={label}><dt>{label}</dt><dd>{value(v)}</dd></div>)}</dl></section></aside></div>
    <footer>预览采用最新帧策略，不保证逐帧保存。仅在手动操作时修改或保存硬件 LUT；不自动加载或保存 UserSet，不写入曝光、ROI 和触发参数。</footer>
  </main>;
}
createRoot(document.getElementById('root')).render(<App/>);
