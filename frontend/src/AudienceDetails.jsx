import React, {useEffect, useState} from 'react';
import {clock, dateTime, number} from './formatting.mjs';
import './monitor-health.css';

const at = value => value ? dateTime(value) : '—';
const numeric = value => value == null ? '—' : number(value);
const signed = value => value > 0 ? `+${numeric(value)}` : numeric(value);
const activity=[['chat_count','已观测弹幕'],['entry_count','已观测进场'],['like_delta','有效新增点赞'],
  ['follow_events','关注事件'],['share_events','分享事件'],['club_joins','加入粉丝团'],['club_upgrades','粉丝团升级'],
  ['gift_quantity','已采集礼物'],['known_diamonds','已知钻石'],['unpriced_quantity','未标价礼物']];
function duration(value){
  if(value==null || value<=0)return '—';
  const seconds=Math.floor(value);
  const hours=Math.floor(seconds/3600),minutes=Math.floor((seconds%3600)/60);
  return `${hours?`${hours} 小时 `:''}${minutes} 分 ${seconds%60} 秒`;
}

// Keep each reading paired with its heading when a narrow drawer stacks the rows.
function AudienceTable({label,rows,rowKey,columns}){
  return <div className="health-table-scroll" tabIndex={0} aria-label={label}>
    <table className={`health-table ${columns.length>5?'audience-wide':''}`}>
      <thead><tr>{columns.map(([name])=><th scope="col" key={name}>{name}</th>)}</tr></thead>
      <tbody>
        {rows.map(row=><tr key={rowKey(row)}>
          {columns.map(([name,render,title])=><td key={name} data-label={name} title={title?.(row)}>{render(row)}</td>)}
        </tr>)}
        {!rows.length&&<tr><td colSpan={columns.length}>暂无记录</td></tr>}
      </tbody>
    </table>
  </div>;
}

function HourlyPerformance({history,sessions,room,path,api}){
  const [chosen,choose]=useState('');
  const [saved,save]=useState(null);
  const target=chosen||room||sessions[0]?.room_id;
  const fromCurrent=target===room&&history.room?.room_id===target;
  useEffect(()=>{
    if(!target||fromCurrent)return;
    const controller=new AbortController();
    api(path+'?room_id='+encodeURIComponent(target),'GET',undefined,{signal:controller.signal})
      .then(data=>{if(!controller.signal.aborted)save({id:target,data});})
      .catch(()=>{if(!controller.signal.aborted)save({id:target,error:true});});
    return ()=>controller.abort();
  },[target,fromCurrent,path,api]);
  const source=fromCurrent?history:saved?.id===target?saved.data:null;
  const hours=(source?.hours||[]).filter(h=>h.room_id===target&&
    [h.rank,h.best_rank,h.popularity,h.supporters,h.observed_popularity_peak,h.observed_supporters_peak,h.popularity_peak].some(n=>n!=null));
  const value=(n,t)=><>{numeric(n)}{n!=null&&t&&<small>{clock(t)}</small>}</>;
  const peak=(n,sampled)=><>{numeric(n)}{sampled!=null&&<small>采样 {numeric(sampled)}</small>}</>;
  return <div className="hour-readings">
    <label>直播场次 <select value={target||''} onChange={e=>choose(e.target.value)}>
      {room&&!sessions.some(s=>s.room_id===room)&&<option value={room}>当前场次</option>}
      {sessions.map(s=><option key={s.room_id} value={s.room_id}>{at(s.first_seen)} 起{room===s.room_id?' · 当前场次':''}</option>)}
    </select></label>
    {source?.room&&<div className="coverage-line">
      <span>最佳小时排名 <b>{numeric(source.room.best_rank)}</b></span>
      <span>排名连续观测 <b>{duration(source.room.rank_seconds)}</b></span>
      <span>PK 活动观测 <b>{duration(source.room.pk_seconds)}</b></span>
      <span>礼物连接覆盖 <b>{duration(source.room.gift_monitor_seconds)}</b></span>
    </div>}
    {!source?<p role="status">{saved?.id===target&&saved.error?'场次读取失败，请重新选择。':'正在读取…'}</p>:
      <AudienceTable label="逐小时榜单记录" rows={hours} rowKey={h=>h.hour} columns={[
        ['北京时间',h=>at(h.hour).slice(0,-3)],
        ['人气末值',h=>value(h.popularity,h.popularity_at)],
        ['助力末值',h=>value(h.supporters,h.supporters_at)],
        ['人气峰值',h=>peak(h.observed_popularity_peak,h.popularity_peak)],
        ['助力峰值',h=>numeric(h.observed_supporters_peak)],
        ['最佳 / 末次排名',h=><>{numeric(h.best_rank)} / {numeric(h.rank)}{!!h.rank_at&&<small>{clock(h.rank_at)}</small>}</>],
      ]}/>}
    <p className="health-note muted">每场最近 48 条小时记录。末值为该小时最后一次有效采样，下方是采样时间。峰值取已收到的精确值，采样峰值另列。时长仅累计连续观测区间，缺失不补零。更早场次可从历史直播场次加载。</p>
  </div>;
}

export function AudienceDetails({row,api}){
  const [history,setHistory]=useState(null);
  const [showHours,setShowHours]=useState(false);
  const [more,setMore]=useState(null);
  const [error,setError]=useState(false);
  const [loading,setLoading]=useState(false);
  const path=`/api/audience/${encodeURIComponent(row.id)}`;
  const room=row.room_id;
  useEffect(()=>{
    let active=true,pending=false;
    async function refresh(){
      if(pending)return;
      pending=true;
      try{
        const next=await api(`${path}${room?`?room_id=${encodeURIComponent(room)}`:''}`,'GET');
        if(active){setHistory(next);setError(false);}
      }catch{if(active)setError(true);}
      finally{pending=false;}
    }
    refresh();
    const timer=setInterval(refresh,15000);
    return ()=>{active=false;clearInterval(timer);};
  },[api,path,room]);

  async function loadMore(kind){
    const cursorKey={days:'next_before_day',sessions:'next_before',followers:'next_before_followers'}[kind];
    const cursor=(more?.[kind]||history)?.[cursorKey];
    if(!cursor || loading)return;
    const query=new URLSearchParams(kind==='sessions'?{before:cursor[0],before_room:cursor[1]}:
      {[kind==='days'?'before_day':'before_followers']:cursor});
    try{
      setLoading(true);
      const page=await api(`${path}?${query}`,'GET');
      setMore(previous=>({...previous,[kind]:{...page,[kind]:[...(previous?.[kind]?.[kind]||[]),...page[kind]]}}));
    }catch{setError(true);}
    finally{setLoading(false);}
  }

  const current=room&&history?.room?.room_id===room?history.room:null;
  const minutes=current?history.minutes||[]:[];
  const activityColumns=activity.filter(([key])=>current?.[key]!=null||minutes.some(item=>item[key]!=null));
  const days=[...(history?.days||[]),...(more?.days?.days||[])];
  const sessions=[...(history?.sessions||[]),...(more?.sessions?.sessions||[])];
  const followers=[...(history?.followers||[]),...(more?.followers?.followers||[])];
  const sceneFollowers=sessions.filter(s=>s.followers_first!=null||s.followers_end!=null);
  if(!history)return <section className="audience-details"><h3>直播场次与在线</h3><p className="muted">{error?'暂时无法读取场次记录':'正在读取场次记录…'}</p></section>;
  return <section className="audience-details">
    <h3>直播场次与在线</h3>
    <div className="health-overview audience-overview">
      <div><span>今日已观测场次</span><strong>{numeric(history.today?.sessions)}</strong></div>
      <div><span>今日有效监测时长</span><strong>{duration(history.today?.monitor_seconds)}</strong><small>在线采样覆盖 {duration(history.today?.online_seconds)}</small></div>
      <div><span>本场平均在线</span><strong>{current?.average_online==null?'—':Math.round(current.average_online).toLocaleString('zh-CN')}</strong></div>
      <div><span>本场有效监测时长</span><strong>{duration(current?.monitor_seconds)}</strong><small>在线采样覆盖 {duration(current?.online_seconds)}</small></div>
    </div>
    {current&&<p className="muted">首次确认 {at(current.first_seen)}{current.detected_end_at?` · 确认结束 ${at(current.detected_end_at)}`:''}</p>}
    <p className="health-note muted">有效监测按连续房间消息计算，平均在线按有效在线采样时间加权。场次时间为软件确认时间。</p>
    {current&&(current.online_peak!=null||current.popularity_peak!=null||current.observed_popularity_peak!=null)&&
      <p className="health-note muted">在线观测峰值 {numeric(current.online_peak)} · 消息峰值 {numeric(current.message_online_peak)} · 每 10 秒采样峰值 {numeric(current.sample_online_peak)}{(current.popularity_peak!=null||current.observed_popularity_peak!=null)?` · 人气接收峰值 ${numeric(current.observed_popularity_peak)}，10 秒采样峰值 ${numeric(current.popularity_peak)}`:''}</p>}
    {error&&<p className="notice warning" role="status">场次数据暂时无法更新，保留已加载记录。</p>}
    {(sessions.length>0||current)&&<details onToggle={e=>setShowHours(e.currentTarget.open)}>
      <summary>逐小时人气、助力与排名</summary>
      {showHours&&<HourlyPerformance {...{history,sessions,room,path,api}}/>}
    </details>}
    {followers.length>0&&<details><summary>粉丝总数 {numeric(followers[0].followers)} · {at(followers[0].at)}</summary>
      <p className="health-note muted">每日净变化比较相邻日期最后一次核实的快照。场次净变化比较场内首次读取与确认结束后读取。</p>
      <AudienceTable label="每日粉丝快照" rows={followers} rowKey={f=>f.day} columns={[
        ['快照时间',f=>at(f.at)],['粉丝总数',f=>numeric(f.followers)],['日快照净变化',f=>signed(f.net)],
      ]}/>
      {(more?.followers||history).next_before_followers&&<button className="secondary" disabled={loading} onClick={()=>loadMore('followers')}>更早粉丝快照</button>}
      {sceneFollowers.length>0&&<AudienceTable label="场次粉丝快照" rows={sceneFollowers} rowKey={s=>s.room_id} columns={[
        ['场次首次确认',s=>at(s.first_seen)],
        ['本场首次读取',s=>numeric(s.followers_first),s=>at(s.followers_first_at)],
        ['结束后读取',s=>numeric(s.followers_end),s=>at(s.followers_end_at)],
        ['快照净变化',s=>signed(s.followers_net)],
      ]}/>}
    </details>}
    {minutes.length>0&&<details><summary>分时在线与互动</summary>
      {activityColumns.length>0&&<div className="health-overview audience-overview">{activityColumns.map(([key,label])=><div key={key}><span>{label}</span><strong>{numeric(current?.[key])}</strong></div>)}</div>}
      <AudienceTable label="分时在线与互动" rows={minutes} rowKey={m=>`${m.minute}:${m.interval_seconds}`} columns={[
        ['北京时间',m=>at(m.minute)],['粒度',m=>`${m.interval_seconds/60} 分钟`],
        ['在线末值',m=>numeric(m.online)],['在线净变化',m=>signed(m.online_net)],['有效覆盖',m=>duration(m.seconds)],
        ...activityColumns.map(([key,label])=>[label,m=>numeric(m[key])]),
      ]}/>
      {activityColumns.length>0&&<p className="health-note muted">互动和礼物只统计本软件有效观测及入库范围，进场按次数统计。</p>}</details>}
    <details><summary>每日直播汇总</summary>
      <AudienceTable label="每日直播汇总" rows={days} rowKey={d=>d.day} columns={[
        ['北京时间',d=>d.day],['已观测场次',d=>numeric(d.sessions)],
        ['平均在线',d=>d.average_online==null?'—':numeric(Math.round(d.average_online))],['在线峰值',d=>numeric(d.online_peak)],
        ['小时人气峰值',d=>numeric(d.observed_popularity_peak)],['小时助力峰值',d=>numeric(d.observed_supporters_peak)],
        ['最佳小时排名',d=>numeric(d.best_rank)],['排名连续观测',d=>duration(d.rank_seconds)],
        ['PK 活动观测',d=>duration(d.pk_seconds)],['礼物连接覆盖',d=>duration(d.gift_monitor_seconds)],
        ['消息监测时长',d=>duration(d.monitor_seconds)],['在线采样覆盖',d=>duration(d.online_seconds)],
      ]}/>
      {(more?.days||history).next_before_day&&<button className="secondary" disabled={loading} onClick={()=>loadMore('days')}>更早日期</button>}</details>
    <details><summary>历史直播场次</summary>
      <AudienceTable label="历史直播场次" rows={sessions} rowKey={s=>s.room_id} columns={[
        ['首次确认',s=>at(s.first_seen)],['确认结束',s=>at(s.detected_end_at)],
        ['消息监测时长',s=>duration(s.monitor_seconds)],['在线采样覆盖',s=>duration(s.online_seconds)],
        ['平均在线',s=>numeric(s.average_online==null?null:Math.round(s.average_online))],['在线观测峰值',s=>numeric(s.online_peak)],
        ['最后有效人气',s=>numeric(s.final_popularity),s=>at(s.final_popularity_at)],
        ['已识别送礼人',s=>(s.sender_coverage==='partial'&&s.unique_senders!=null?'至少 ':'')+numeric(s.unique_senders),
          s=>s.sender_coverage==='partial'?'旧版保留期内只能核对部分身份':undefined],
      ]}/>
      {(more?.sessions||history).next_before&&<button className="secondary" disabled={loading} onClick={()=>loadMore('sessions')}>更早场次</button>}</details>
  </section>;
}
