import React, { useEffect, useState } from "react";
import { giftFlowNotice } from './monitoring.mjs';

export function CollectorStatus({ row, onScope, onDiagnostics, busy }) {
  const d = row.diagnostics;
  const gifts = d?.methods?.WebcastGiftMessage || 0;
  const ignored = Object.values(d?.gift_ignored || {}).reduce((a,b) => a+b,0);
  const waiting = d && (row.gift_status ? row.gift_status === 'collecting' : row.status === 'live') && !gifts && Date.now()/1000-d.since > 60;
  return <div className="collector-status">
    <div className="collector-controls"><label>礼物统计范围 <select aria-label="礼物统计范围" value={row.gift_scope || "anchor"} disabled={busy} onChange={e=>onScope(e.target.value)}><option value="anchor">房间主账号</option><option value="room">全直播间（含麦上嘉宾）</option></select></label><button className="text-button" onClick={onDiagnostics}>采集诊断</button></div>
    <p className="form-hint">{row.gift_scope === "room" ? "统计该直播间实际监测到的全部收礼；切换前漏采的嘉宾礼物无法补回。" : "仅统计送给房间主账号的礼物。语音厅送给麦上嘉宾的礼物需选择全直播间。"}</p>
    {d && <p className="collector-counters">礼物轻量消息 · 数据包 {d.packets} · 标准礼物消息 {gifts} · 入库数量 {d.stored_quantity} · 过滤/重复 {ignored} · 解析异常 {d.parse_errors} · 入库异常 {d.storage_errors}</p>}
    {(giftFlowNotice(row) || waiting) && <div className="notice warning inline">{giftFlowNotice(row) || '尚未收到标准礼物消息，这不等于直播间没有送礼。'} 请打开采集诊断核对消息类型；程序不会仅凭无礼物反复重连。</div>}
  </div>;
}

export function DiagnosticsDialog({ Modal, onClose, connectionDiagnostics }) {
  const [report,setReport] = useState(null);
  const [message,setMessage] = useState("");
  useEffect(()=>{
    let cancelled=false,pending=false;const controller=new AbortController();
    async function load(){ if(pending||cancelled)return;pending=true;try { const response=await fetch(`/api/diagnostics?client_version=${encodeURIComponent(__APP_VERSION__)}`,{cache:'no-store',signal:controller.signal}); if(!response.ok) throw new Error('诊断暂时无法读取'); const data=await response.json(); const page=connectionDiagnostics?.();if(page)data.page_connection=page; if(!cancelled)setReport(data); } catch(error){ if(!cancelled&&error.name!=='AbortError')setMessage(error.message); }finally{pending=false;} }
    load(); const timer=setInterval(load,3000); return ()=>{cancelled=true;controller.abort();clearInterval(timer);};
  },[connectionDiagnostics]);
  const content=JSON.stringify(report,null,2);
  async function copy(){try{await navigator.clipboard.writeText(content);setMessage('已复制诊断，可直接粘贴给维护者');}catch{setMessage('复制未完成，可使用保存诊断，或选中文字手动复制');}}
  function save(){const url=URL.createObjectURL(new Blob([content],{type:'application/json'}));const a=document.createElement('a');a.href=url;a.download='抖音直播监控-采集诊断.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);}
  return <Modal title="采集诊断" className="diagnostics-modal" onClose={onClose}><p className="form-hint">包含运行版本、请求阶段与耗时、最近失败、关闭原因和有界安全事件，用于区分资料读取、连接、解析及入库问题。不含 Cookie、登录凭据或消息原文；旧版未记录的信息无法补回。</p><textarea className="diagnostics-content" aria-label="采集诊断内容" readOnly value={report ? content : '正在读取…'} rows={16}/>{message && <p className="form-hint" role="status">{message}</p>}<div className="modal-actions"><button className="secondary" onClick={onClose}>关闭</button><button className="secondary" disabled={!report} onClick={save}>保存诊断</button><button className="primary" disabled={!report} onClick={copy}>复制诊断</button></div></Modal>;
}
