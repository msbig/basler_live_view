import React, {useEffect, useRef, useState} from 'react';

import {makeCurve} from './curve.js';

const linear = [[0,0],[255,255]];
function validPoints(p) {
  return Array.isArray(p) && p.length>=2 && p.length<=256 && p.every((v,i)=>Array.isArray(v)&&v.length===2&&v.every(n=>Number.isInteger(n)&&n>=0&&n<=255)&&(!i||v[0]>p[i-1][0])) && p[0][0]===0 && p.at(-1)[0]===255;
}
const clamp=(v,a,b)=>Math.max(a,Math.min(b,Math.round(v)));
function saveFile(name,text,type) {
  const url=URL.createObjectURL(new Blob([text],{type}));
  const link=document.createElement('a'); link.href=url; link.download=name; link.click(); setTimeout(()=>URL.revokeObjectURL(url),1000);
}
export default function LutEditor({api,status,online}) {
  const [points,setPoints]=useState(linear);
  const [selected,setSelected]=useState(0);
  const [enabled,setEnabled]=useState(false);
  const [gamma,setGamma]=useState(.6);
  const [error,setError]=useState('');
  const [busy,setBusy]=useState(false);
  const graph=useRef(null), drag=useRef(null), file=useRef(null), queue=useRef(Promise.resolve());
  const lut=status.lut||{}, job=lut.job||{}, streaming=online&&status.state==='streaming';
  const features=status.features||{};
  const hik=features.vendor==='HIKROBOT';
  const bank=features.lut_bank||'当前表';
  const hw=lut.hardware_enabled, locked=busy||job.state==='running';
  const [mode,setMode]=useState('pchip');
  const curve=React.useMemo(()=>makeCurve(points,mode),[points,mode]);
  const table=curve.sample(256).map(Math.round);
  const signature=table.join(',');
  const available=streaming&&hw===false&&!locked;
  // Serialize debounced preview updates; never write hardware while dragging.
  useEffect(()=>{
    if(!streaming||hw!==false||locked) return;
    let canceled=false;
    const t=setTimeout(()=>{
      queue.current=queue.current.catch(()=>{}).then(async()=>{
        if(canceled) return;
        try {await api('lut/software',{values:signature.split(',').map(Number),enabled}); if(!canceled)setError('');}
        catch(e){if(!canceled)setError(e.message);}
      });
    },70);
    return ()=>{canceled=true;clearTimeout(t);};
  },[signature,enabled,streaming,hw,locked]);
  useEffect(()=>{if(hw!==false) setEnabled(false);},[hw]);
  function preset(p){setPoints(p);setSelected(0);}
  function gammaPreset(g){setGamma(g);preset(Array.from({length:18},(_,i)=>{const x=i*15;return [x,Math.round(255*(x/255)**g)];}));}
  function coords(e){const svg=graph.current;const pt=svg.createSVGPoint();pt.x=e.clientX;pt.y=e.clientY;const p=pt.matrixTransform(svg.getScreenCTM().inverse());return [clamp((p.x-36)/260*255,0,255),clamp((224-p.y)/200*255,0,255)];}
  function startDrag(e,i){e.stopPropagation();drag.current=i;setSelected(i);graph.current.setPointerCapture(e.pointerId);}
  function move(e){if(drag.current===null)return;const i=drag.current,[x,y]=coords(e);setPoints(old=>old.map((p,j)=>j===i?[i===0?0:i===old.length-1?255:clamp(x,old[i-1][0]+1,old[i+1][0]-1),y]:p));}
  function addPoint(e){if(locked)return;const [x,y]=coords(e);if(x===0||x===255||points.some(p=>p[0]===x))return;const next=[...points,[x,y]].sort((a,b)=>a[0]-b[0]);setPoints(next);setSelected(next.findIndex(p=>p[0]===x));}
  function changeValue(axis,value){if(!Number.isFinite(value))return;setPoints(old=>old.map((p,i)=>i===selected?(axis===0?[i===0?0:i===old.length-1?255:clamp(value,old[i-1][0]+1,old[i+1][0]-1),p[1]]:[p[0],clamp(value,0,255)]):p));}
  async function importFile(e){const f=e.target.files?.[0];if(!f)return;try{
    const text=await f.text();let p, importedMode='linear';
    if(f.name.toLowerCase().endsWith('.csv')){
      const lines=text.trim().split(/\r?\n/);if(/^\s*index\s*,\s*value\s*$/i.test(lines[0]))lines.shift();p=lines.map(l=>l.split(',').map(v=>Number(v.trim())));
      if(p.length!==256||p.some((v,i)=>v[0]!==i))throw new Error('CSV 必须是完整的 256 行 Index,Value 表');
    }else{const d=JSON.parse(text);p=d.points;importedMode=d.mode??'linear';
      if(!['linear','pchip'].includes(importedMode))throw new Error('不支持的插值模式');}
    if(!validPoints(p))throw new Error('曲线数据无效：需包含 0 和 255 端点、严格递增的整数 X 与 0–255 的 Y');preset(p);setMode(importedMode);setError('');
  }catch(e){setError(e.message);}finally{e.target.value='';}}
  async function hardware(action){
    if(action==='apply'&&!window.confirm(`将覆盖 ${status.serial} 的 LUT（${bank}）并短暂停采。部分相机会实时保存。不会自动恢复原表。确认写入？`))return;
    if(action==='save'&&!window.confirm(`将相机 ${status.serial} 内的 ${bank} 保存到设备，可能覆盖之前保存的表。未写入的编辑不会保存，也不会修改上电参数集。确认保存？`))return;
    setBusy(true);setError('');setEnabled(false);
    try{await queue.current;await api('lut/hardware',{action,...(action==='apply'?{values:table,samples:curve.sample(4096)}:{})});}
    catch(e){setError(e.message);}finally{setBusy(false);}
  }
  const hist=lut.histogram||[], after=lut.histogram_after||[];
  const hmax=Math.max(1,...hist,...after);
  const pathFor=h=>h.map((n,i)=>`${i?'L':'M'}${36+i/255*260} ${224-Math.log1p(n)/Math.log1p(hmax)*200}`).join(' ');
  const p=points[selected]||points[0];
  return <section className="panel lut-editor">
    <div className="panelhead"><span>LUT Editor</span><span className="muted">0–255 归一化</span></div>
    <div className="lut-body">
      <label className="checkline"><input type="checkbox" checked={enabled} disabled={!available} onChange={e=>setEnabled(e.target.checked)}/> 软件 LUT 实时对比</label>
      <div className="lut-row" role="group" aria-label="插值模式">
        <span>插值</span>
        {['pchip','linear'].map(m=><button key={m} aria-pressed={mode===m} className={mode===m?'primary':''} disabled={locked} onClick={()=>setMode(m)}>{m==='pchip'?'平滑 PCHIP':'分段线性'}</button>)}
      </div>
      <div className="lut-note">拖动控制点；双击空白添加。灰色 / 蓝色直方图为映射前 / 后（对数刻度）。</div>
      <svg className="lut-graph" ref={graph} viewBox="0 0 310 254" onDoubleClick={addPoint} onPointerMove={move} onPointerUp={()=>{drag.current=null;}} onPointerCancel={()=>{drag.current=null;}} onLostPointerCapture={()=>{drag.current=null;}}>
        <rect x="36" y="24" width="260" height="200" fill="#101820"/>
        {[0,64,128,192,255].map(v=><g key={v}><path d={`M${36+v/255*260} 24 V224 M36 ${224-v/255*200} H296`} stroke="#324254" strokeWidth=".7"/><text x={36+v/255*260} y="239" textAnchor="middle">{v}</text><text x="30" y={228-v/255*200} textAnchor="end">{v}</text></g>)}
        <path d={pathFor(hist)} stroke="#66778a" fill="none" opacity=".65" pointerEvents="none"/>
        {lut.software_enabled&&<path d={pathFor(after)} stroke="#528fd1" fill="none" opacity=".6" pointerEvents="none"/>}
        <path d="M36 224 L296 24" stroke="#68798b" strokeDasharray="4 4" fill="none" pointerEvents="none"/>
        <path d={curve.path((x,y)=>`${36+x/255*260} ${224-y/255*200}`)} stroke="#65b2ff" strokeWidth="2" fill="none" pointerEvents="none"/>
        {points.map(([x,y],i)=><circle key={i} cx={36+x/255*260} cy={224-y/255*200} r={i===selected?5.3:3.5} fill={i===selected?'#e3efff':'#65b2ff'} stroke="#16334f" onPointerDown={e=>!locked&&startDrag(e,i)} onDoubleClick={e=>e.stopPropagation()} />)}
        <text x="166" y="252" textAnchor="middle">输入灰度</text><text x="36" y="15">输出灰度</text>
      </svg>
      <div className="lut-row"><label>X <input type="number" min="0" max="255" value={p[0]} disabled={locked||selected===0||selected===points.length-1} onChange={e=>changeValue(0,e.target.valueAsNumber)}/></label><label>Y <input type="number" min="0" max="255" value={p[1]} disabled={locked} onChange={e=>changeValue(1,e.target.valueAsNumber)}/></label><button disabled={locked||selected===0||selected===points.length-1} onClick={()=>{setPoints(points.filter((_,i)=>i!==selected));setSelected(0);}}>删除点</button></div>
      <div className="lut-row presets"><button disabled={locked} onClick={()=>preset(linear)}>重置</button><button disabled={locked} onClick={()=>gammaPreset(.5)}>暗部增强</button><button disabled={locked} onClick={()=>preset([[0,0],[64,32],[128,128],[192,224],[255,255]])}>S 曲线</button><button disabled={locked} onClick={()=>preset([[0,255],[255,0]])}>反色</button></div>
      <label className="gamma-line">Gamma {gamma.toFixed(2)}<input type="range" min="0.2" max="3" step="0.05" value={gamma} disabled={locked} onChange={e=>gammaPreset(Number(e.target.value))}/></label>
      <div className="lut-row presets"><button disabled={locked} onClick={()=>file.current.click()}>导入</button><button onClick={()=>saveFile('curve.json',JSON.stringify({version:2,points,mode},null,2),'application/json')}>JSON</button><button onClick={()=>saveFile('lut.csv','Index,Value\n'+table.map((v,i)=>`${i},${v}`).join('\n'),'text/csv')}>CSV</button><input ref={file} type="file" accept=".json,.csv" hidden onChange={importFile}/></div>
      <div className="lut-hardware"><strong>相机硬件 LUT</strong><div className="lut-note">{hw===true?'已启用 · 左侧为相机映射后的输出':hw===false?'已关闭 · 可进行软件对比':'未读取 / 不支持'} {lut.meta?.entries?`· ${lut.meta.entries} 项 / 步长 ${lut.meta.index_step}`:''}</div>
      <div className="lut-row"><button className="primary" disabled={!streaming||!lut.hardware_supported||locked||features.gamma_enabled} onClick={()=>hardware('apply')}>写入并启用</button><button disabled={!streaming||!lut.hardware_supported||locked} onClick={()=>hardware('disable')}>关闭硬件 LUT</button></div>
      {job.message&&<div className={job.state==='error'?'lut-error':'lut-note'}>{job.message}</div>}
      {hik&&<div className="lut-note">当前表 · {bank} {features.lut_index_max!=null&&`· 输入 0–${features.lut_index_max} / 输出 0–${features.lut_value_max}`}</div>}
      {features.lut_save&&<button disabled={!streaming||locked||!hw||!lut.meta?.entries||job.state==='error'} onClick={()=>hardware('save')}>保存已写入的 LUT 到相机</button>}
      {hik&&features.gamma_enabled&&<div className="lut-error">请先在 MVS 中关闭 Gamma 后重连，再写入 LUT。</div>}
      {hik&&features.pixel_format?.startsWith('Bayer')&&<div className="lut-note">Bayer 原始输出可能绕过硬件 LUT。回读成功仅确认表值，请用实拍画面核对效果。</div>}
      <div className="lut-note">写入期间短暂停采，不自动保存 UserSet。软件预览使用 8 位图像{hik?'，彩色图逐通道映射':''}，与相机输出可能有差异。</div></div>
      {error&&<div className="lut-error" role="alert">{error}</div>}
    </div>
  </section>;
}
