import React,{useState,useEffect,useRef} from 'react';
import {watchEngine} from './watch.mjs';
import {dateTime} from './formatting.mjs';

const limits={online:'在线达到（人）',swing:'5 分钟在线涨跌（人）',rank:'进入小时榜前 N 名',popularity:'60 秒内人气增加',supporters:'60 秒内助力增加',score:'PK 积分达到',gift:'单次有效新增（钻）',mentions:'60 秒关键词次数',cooldown:'同类冷却（秒）'};
const options={enabled:'开启提醒',sound:'声音',live:'开播 / 下播',pk:'PK 开始 / 结束',stale:'数据停更'};
function beep(ctx){
  if(!ctx||ctx.state!=='running')return;
  const tone=ctx.createOscillator(),gain=ctx.createGain();
  tone.frequency.value=740;gain.gain.value=0.06;
  gain.gain.exponentialRampToValueAtTime(.001,ctx.currentTime+.25);
  tone.connect(gain).connect(ctx.destination);tone.start();tone.stop(ctx.currentTime+.28);
}
export function Watch({api,notify,rows,ranks,data,Modal,open,close,onUnreadChange}){
  const engine=useRef(null),audio=useRef(null);
  const openRef=useRef(open);
  openRef.current=open;
  const [rules,setRules]=useState(null),[draft,setDraft]=useState(null),[error,setError]=useState(''),[events,setEvents]=useState([]);
  const [busy,setBusy]=useState(false);
  useEffect(()=>{
    function unlock(){
      if(rules?.sound&&!audio.current&&window.AudioContext)audio.current=new AudioContext();
      if(audio.current?.state==='suspended')audio.current.resume().catch(()=>{});
    }
    window.addEventListener('pointerdown',unlock);
    window.addEventListener('keydown',unlock);
    return()=>{window.removeEventListener('pointerdown',unlock);window.removeEventListener('keydown',unlock);};
  },[rules]);
  useEffect(()=>()=>{audio.current?.close();audio.current=null;},[]);
  useEffect(()=>{
    if(!data||rules)return;
    let ignore=false;
    api('/api/watch-rules','GET').then(v=>{if(!ignore)setRules(v);}).catch(e=>{if(!ignore)setError(e.message);});
    return()=>{ignore=true;};
  },[api,!!data,!!rules,open]);
  useEffect(()=>{
    if(open){setDraft(rules);if(rules)setError('');onUnreadChange?.(0);}
  },[open,rules,onUnreadChange]);
  useEffect(()=>{
    engine.current??=watchEngine();
    const fresh=engine.current(rows,ranks,data?.server_time,data?.client_connection_epoch,rules);
    if(!fresh.length)return;
    setEvents(list=>[...fresh.reverse(),...list].slice(0,150));
    if(!openRef.current)onUnreadChange?.(count=>Math.min(150,count+fresh.length));
    notify(fresh[0].name+' · '+fresh[0].label+(fresh.length>1?' 等 '+fresh.length+' 条提醒':''));
    if(rules.sound)beep(audio.current);
  },[rows,ranks,data,rules,notify,onUnreadChange]);
  if(!open)return null;
  function enableAudio(){
    if(!window.AudioContext){setError('当前浏览器不支持声音提醒');return;}
    audio.current??=new AudioContext();
    audio.current.resume().then(()=>beep(audio.current)).catch(()=>setError('当前浏览器不允许播放提示音'));
  }
  async function save(e){
    e.preventDefault();setError('');
    if(draft.mentions&&!draft.keyword.trim()){setError('请填写触发关键词');return;}
    if(draft.sound)enableAudio();
    setBusy(true);
    try{setRules(await api('/api/watch-rules','PUT',draft));notify('提醒设置已保存');}
    catch(e){setError(e.message);}finally{setBusy(false);}
  }
  return <Modal title="监控提醒" icon="bell" className="watch-dialog" closeText onClose={close}>
    {error&&<p role="alert">{error}</p>}
    {draft&&<form onSubmit={save}>
      <div className="insight-bar">{Object.entries(options).map(([id,name])=><label key={id}><input type="checkbox" checked={draft[id]} onChange={e=>setDraft({...draft,[id]:e.target.checked})}/>{name}</label>)}
      <button type="button" className="text-button" onClick={enableAudio}>启用并试听</button></div>
      <div className="watch-grid">{Object.entries(limits).map(([id,name])=><label key={id}>{name}
        <input type="number" required min={id==='cooldown'?10:0} max={({rank:100,mentions:10000,cooldown:3600})[id]||1e11}
          value={draft[id]} onChange={e=>setDraft({...draft,[id]:e.target.value===''?'':+e.target.value})}/></label>)}
        <label>关键词（原文包含）<input maxLength={40} value={draft.keyword} onChange={e=>setDraft({...draft,keyword:e.target.value})}/></label></div>
      <div className="insight-bar"><small>阈值为 0 时关闭该项。仅在网页运行时提醒，首次加载及重连重建基线。关键词需开弹幕采集。重开网页后点击一次以启用声音。</small>
      <button className="primary" disabled={busy}>保存规则</button></div>
    </form>}
    <div className="insight-bar"><b>本页事件 · {events.length} / 150</b><button className="text-button" onClick={()=>setEvents([])}>清空</button></div>
    <div className="insight-scroll" aria-live="polite">{events.length?events.map((e,i)=><div className="event-item" key={i}><time>{dateTime(e.at)}</time><strong>{e.name}</strong>{e.label}</div>):'暂无触发记录'}</div>
  </Modal>;
}
