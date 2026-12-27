import React,{useState} from 'react';
import {ACTIVE_GUEST_STATES,guestAccessLabel} from './guest-access.mjs';
export {guestAccessLabel} from './guest-access.mjs';
import './guest-access.css';

export function GuestAccessDialog({Modal,api,state,onClose,initialUrl='',runUrl=''}){
  const [url,setUrl]=useState(initialUrl),[busy,setBusy]=useState(false),[error,setError]=useState('');
  const stages=state?.stage_history?.map(s=>s.stage)||[],history=new Set(stages);
  const active=ACTIVE_GUEST_STATES.has(state?.state),waitDone=stages.lastIndexOf('waiting_backoff')>=0&&stages.lastIndexOf('checking')>stages.lastIndexOf('waiting_backoff');
  async function action(path,body){
    setBusy(true);setError('');
    try{await api(path,'POST',body);}catch(e){setError(e.message);}finally{setBusy(false);}
  }
  function close(){
    if(active)void api('/api/guest/cancel').catch(()=>{});
    onClose();
  }
  return <Modal title="独立游客访问验证" onClose={close}>
    <p className="form-hint">这个窗口只用于正常完成人工验证码，无需登录账号或扫码。抖音账号登录和礼物采集保持独立。</p>
    <label className="form-label">核验直播间链接（留空使用已有主播或最近添加的链接）</label>
    <input className="text-input" aria-label="游客核验直播间链接" value={active&&runUrl?runUrl:url} disabled={active||busy} onChange={e=>setUrl(e.target.value)} placeholder="https://live.douyin.com/…"/>
    <ol className="guest-verification-steps" aria-label="游客核验阶段">
      {[['人工确认',Boolean(state?.manual_confirmed_at),state?.state==='waiting'],['退避等待',waitDone,state?.state==='waiting_backoff'],['轻量核验',state?.proof?.identity_verified===true,state?.state==='checking'],['资料保存',history.has('resuming'),state?.state==='saving'],['恢复监控',state?.state==='verified',state?.state==='resuming']].map(([label,done,current],i)=><li key={label} className={current?'current':done?'done':''}><span>{done?'✓':i+1}</span>{label}</li>)}
    </ol>
    <div className="login-state"><strong>{guestAccessLabel(state?.state)}</strong><p role="status">{state?.message||'可通过独立窗口核验游客访问。'}</p></div>
    {state?.platform_verification_visible&&<p className="form-hint">平台正在显示人工验证，请在独立游客窗口中完成。</p>}
    {state?.retry_after>0&&<p className="form-hint" role="status">{state.state==='waiting_backoff'?`已保留本次人工验证上下文，约 ${state.retry_after} 秒后按预算核验；可随时取消。`:`仍有约 ${state.retry_after} 秒访问退避，完成人工确认后将等待，不提前请求。`}</p>}
    {state?.error_kind&&<p className="form-hint">{({platform_verification:'平台再次要求人工验证，本次没有保存新游客资料。',platform_limit:'平台访问限制仍然有效，请遵守退避时间。',identity:'主播身份未通过核验，未保存新游客资料。',browser:'临时验证浏览器异常，未保存新游客资料。',timeout:'本次等待或轻量核验已超时，可稍后重新开始。',save:'轻量核验通过但资料保存失败，未宣告恢复。',recovery:'资料保存通过，恢复监控通知失败，请查看采集诊断。',lightweight:'轻量接口尚未通过，未宣告恢复。'})[state.error_kind]}</p>}
    <p className="form-hint">完成后点击“核验轻量访问”。只有实际身份与状态查询通过才关闭窗口并保存游客会话；浏览器页面正常不等于实时采集已恢复。</p>
    {error&&<p className="form-error" role="alert">{error}</p>}
    <div className="modal-actions">
      <button className="secondary" onClick={close}>{active?'取消验证':'关闭'}</button>
      <button className="secondary" disabled={busy||['saving','resuming'].includes(state?.state)} onClick={()=>action('/api/guest/verify',{url})}>{active?'显示验证窗口':'打开游客验证窗口'}</button>
      <button className="primary" disabled={busy||!state?.can_confirm} onClick={()=>action('/api/guest/confirm')}>核验轻量访问</button>
    </div>
  </Modal>;
}
