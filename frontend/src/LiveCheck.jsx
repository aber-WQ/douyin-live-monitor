import {dateTime} from './formatting.mjs';
import React,{useEffect,useState} from 'react';
import {liveCheckLabel} from './live-status.mjs';
import {needsGuestVerification} from './guest-access.mjs';

export function LiveCheck({row,now,api,guest,onGuestVerify,compact=false}){
 const [pending,setPending]=useState(false),[feedback,setFeedback]=useState(''),[failed,setFailed]=useState(false),[cooldown,setCooldown]=useState(0);
 const check=row.status_check||{};
 const [clock,setClock]=useState(now);
 const seconds=Math.max(0,Math.ceil(cooldown-Math.max(now,clock)));
 useEffect(()=>{
  if(!seconds)return;
  const timer=setTimeout(()=>setClock(Date.now()/1000),1000);
  return()=>clearTimeout(timer);
 },[seconds]);
 async function request(){
  setPending(true);setFeedback('');setFailed(false);
  try{
   const result=await api(`/api/streamers/${row.id}/check-live`,'POST');
   const requestedAt=Date.now()/1000;setClock(requestedAt);
   if(result.retry_after){setCooldown(requestedAt+result.retry_after);setFeedback(`请等待 ${result.retry_after} 秒后再检查`);}
   else{setCooldown(requestedAt+10);setFeedback(result.already_checking?'正在检查':'已安排检查');}
  }catch(e){setFeedback(e.message);setFailed(true);}finally{setPending(false);}
 }
 return <div className={`live-check${compact?' concise':''}`}>
  {onGuestVerify&&needsGuestVerification(row,guest)&&<button type="button" className="text-button" title="此直播间单独要求验证，使用统一游客访问窗口" onClick={()=>onGuestVerify(row.url)}>处理验证</button>}
  {!compact&&<span title={check.checked_at?`最近有效状态：${dateTime(check.checked_at)}`+(check.using_last_confirmation?'；本次读取失败，沿用原确认时间，最多保留60秒，过期后只作历史参考':check.error_code?'；本次未取得有效状态，该时间仅为上次确认时间':check.source==='room_enter_offline'?'；接口已明确未开播，网页复核暂不可用，继续定时检查':check.source==='room_page_offline'?'；网页资料已匹配主播身份并明确未开播，接口资料暂缺，继续定时检查':''):undefined}>{liveCheckLabel(row,now)}</span>}
  <button type="button" className="text-button" disabled={pending||check.checking||seconds>0} onClick={request}
   aria-label={`立即检查${row.nickname}开播状态`} title="检查开播状态；不会恢复已暂停的监控或重建正常连接">
   {pending||check.checking?'检查中…':seconds>0?`${seconds}秒后可检查`:'立即检查'}
  </button>
  {feedback&&<span className={failed?'live-check-error':'sr-only'} role={failed?'alert':'status'}>{feedback}</span>}
 </div>;
}
