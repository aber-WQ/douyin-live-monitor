import React,{useEffect,useState} from 'react';
import {dateTime,number} from './formatting.mjs';

const fields={avg:'平均在线',peak:'在线峰值',peak_factor:'峰值/均值',chats:'弹幕/分',entries:'进场/分',likes:'点赞/分',diamonds:'已知钻石/时',
  intensity:'弹幕/千在线人分',observed:'有效监测(分)',fans:'净涨粉',fans_hour:'净涨粉/时'};
const show=(r,k)=>r?.[k]==null?'—':number(+((k==='observed'?r[k]/60:r[k]).toFixed(2)));
const gap=(x,y)=>x==null||y==null||y<=0?'—':((x-y)>0?'+':'')+((x-y)*100/y).toFixed(1)+'%';
const duration=x=>x==null?'—':Math.round(x/60)+' 分';
function Selector({value,set,opts,title}){
  return <select aria-label={title} value={value} onChange={e=>set(e.target.value)}>
    {Object.entries(opts).map(([v,name])=><option key={v} value={v}>{name}</option>)}</select>;
}
export function Comparison({rows,api}){
  const [ids,setIds]=useState(()=>rows.slice(0,5).map(r=>r.id));
  const [tab,setTab]=useState('recent'),[days,setDays]=useState('30'),[minutes,setMinutes]=useState('0'),[period,setPeriod]=useState('all');
  const [basis,setBasis]=useState('value');
  const [metric,setMetric]=useState('avg'),[date,setDate]=useState(''),[focus,setFocus]=useState(''),[search,setSearch]=useState('');
  const [records,setRecords]=useState(null),[error,setError]=useState(''),[version,refresh]=useState(0);
  const daily=tab==='calendar',fans=tab==='fans',rhythm=tab==='rhythm';
  const span=daily||fans?'0':minutes,block=fans?'all':period;
  useEffect(()=>{
    const c=new AbortController();
    setRecords(null);setError('');
    const timer=setTimeout(()=>{
      if(!ids.length){setRecords([]);return;}
      api('/api/performance','POST',{ids,days:+days,period:daily?'all':block,block:daily&&block!=='all'?+block:null,minutes:+span},{signal:c.signal})
        .then(r=>{if(!c.signal.aborted)setRecords(r);}).catch(e=>{if(!c.signal.aborted)setError(e.message);});
    },180);
    return()=>{clearTimeout(timer);c.abort();};
  },[ids,days,block,span,version,api,daily]);
  const options=Object.fromEntries(Object.entries(fields).filter(([key])=>!(daily||+span)||!key.startsWith('fans')));
  const key=options[metric]?metric:'avg';
  const list=records||[],active=list.find(r=>r.id===focus)||list[0];
  const dates=[...new Set(list.flatMap(r=>r.calendar.map(c=>c.day)))].sort().reverse();
  const selected=dates.includes(date)?date:dates[0];
  const ranking=list.map(r=>({...r,current:daily?r.calendar.find(c=>c.day===selected):r.sessions[0]}))
    .sort((a,b)=>(b.current?.[key]??-Infinity)-(a.current?.[key]??-Infinity));
  const peak=Math.max(1,...ranking.map(r=>r.current?.[key]||0));
  const columns=[key,...['avg','peak','chats','entries','likes','diamonds'].filter(k=>k!==key)].slice(0,5);
  return <section className="comparison panel">
    <div className="insight-bar"><h2>主播对比</h2><div className="segments">
      {Object.entries({recent:'最近一场',history:'历史场次',calendar:'同日对比',rhythm:'直播规律',fans:'粉丝变化'}).map(([id,name])=>
        <button key={id} aria-pressed={tab===id} onClick={()=>setTab(id)}>{name}</button>)}</div>
      <button className="secondary" onClick={()=>refresh(v=>v+1)}>刷新本地数据</button>
    </div>
    <div className="insight-bar">
      <details className="pick-anchors"><summary>选择主播 · {ids.length}/20 ▾</summary><div>
        <input value={search} placeholder="搜索主播" onChange={e=>setSearch(e.target.value)}/>
        <div className="pick-actions">
          <button type="button" className="text-button" onClick={()=>setIds(rows.filter(r=>r.enabled&&r.stream_status==='live').slice(0,20).map(r=>r.id))}>选在播</button>
          {[...new Set(rows.map(r=>r.group_name).filter(Boolean))].map(group=>
            <button key={group} type="button" className="text-button" onClick={()=>setIds(rows.filter(r=>r.group_name===group).slice(0,20).map(r=>r.id))}>{group}</button>)}
          <button type="button" className="text-button" onClick={()=>setIds([])}>清空</button>
        </div>
        {rows.filter(r=>{const needle=search.trim().toLocaleLowerCase();return !needle||String(r.nickname||'').toLocaleLowerCase().includes(needle);}).map(r=><label key={r.id}><input type="checkbox" checked={ids.includes(r.id)}
          disabled={ids.length>=20&&!ids.includes(r.id)} onChange={e=>setIds(e.target.checked?[...ids,r.id]:ids.filter(id=>id!==r.id))}/>{r.nickname}</label>)}</div></details>
      <Selector title="日期范围" value={days} set={setDays} opts={{7:'近7天',30:'近30天',90:'近90天'}}/>
      {!fans&&!rhythm&&<>
        {!daily&&<Selector title="阶段" value={minutes} set={setMinutes} opts={{0:'整场已观测',15:'接入后15分钟',30:'接入后30分钟',60:'接入后60分钟'}}/>}
        <Selector title={daily?"统一观测时段":"首次监测时段"} value={period} set={setPeriod} opts={{all:daily?'全天':'全天首次监测',0:'00–06 时',1:'06–12 时',2:'12–18 时',3:'18–24 时'}}/></>}
      {daily&&<Selector title="对比日期" value={selected||''} set={setDate} opts={Object.fromEntries(dates.map(d=>[d,d]))}/>}
      {!fans&&!rhythm&&<Selector title="对比指标" value={key} set={setMetric} opts={options}/>}
      {tab==='recent'&&<Selector title="比较基准" value={basis} set={setBasis} opts={{value:'此前最多 7 场中位数',mean:'此前最多 7 场均值'}}/>}
      {(fans||tab==='history')&&<Selector title="当前主播" value={active?.id||''} set={setFocus} opts={Object.fromEntries(list.map(r=>[r.id,r.name]))}/>}
    </div>
    {!active?<p role="status">{error||(records?'请选择有记录的主播':'正在读取本地记录…')}</p>:rhythm?
      <div className="insight-scroll"><table className="insight-table"><thead><tr><th>主播</th><th>首次观测日期数</th><th>场次</th><th>累计有效监测</th><th>已结束场均监测</th><th>最近场次接入</th></tr></thead>
      <tbody>{list.map(({name,id,rhythm:r})=><tr key={id}><td>{name}</td><td>{r.days}</td><td>{r.rounds}</td><td>{duration(r.duration)}</td><td>{duration(r.avg_seconds)}</td><td>{r.latest?dateTime(r.latest):'—'}</td></tr>)}</tbody></table></div>:fans?
      <div className="insight-scroll"><table className="insight-table"><thead><tr><th>主播</th><th>末次快照</th><th>粉丝总数</th><th>较前一天净变化</th></tr></thead>
      <tbody>{active.followers.map(f=><tr key={f.day}><td>{active.name}</td><td>{dateTime(f.at)}</td><td>{number(f.followers)}</td><td>{number(f.change)}</td></tr>)}</tbody></table>
      {!active.followers.length&&<p>暂无精确粉丝快照</p>}</div>:
      <div className="insight-scroll"><table className="insight-table"><thead><tr>
        <th>{tab==='history'?'首次观测':'主播'}</th><th>{daily?'场次 / 监测':'监测 / 在线覆盖'}</th>
        {columns.map(k=><th key={k}>{fields[k]}</th>)}{tab!=='history'&&<><th>{daily?"上一天":basis==="mean"?"此前均值":"此前中位数"}</th><th>变化</th></>}</tr></thead>
        <tbody>{(tab==='history'?active.sessions.map(r=>({...active,current:r})):ranking).map(r=>{
          const x=r.current,prior=daily&&x&&r.calendar.find(d=>d.at===x.at-86400);
          const ref=daily?(prior?{value:prior[key]}:null):{value:r.reference[key]?.[basis],n:r.reference[key]?.n};
          return <tr key={r.id+':'+x?.room}>
            <td>{tab==='history'?dateTime(x.at):<button className="text-button" onClick={()=>{setFocus(r.id);setTab('history');}}>{r.name}</button>}
              {!daily&&x&&<small>{tab==='history'?(x.closed?'已结束':'未确认结束'):dateTime(x.at)}</small>}</td>
            <td title={'礼物监测 '+duration(x?.gift_seconds)}>{daily?number(x?.sessions)+' / '+duration(x?.observed):duration(x?.observed)+' / '+duration(x?.online_seconds)}</td>
            {columns.map(k=><td key={k}><span className={k===key?'compare-meter':''} style={{'--ratio':Math.min(100,Math.max(0,(x?.[k]||0)/peak*100))+'%'}}>{show(x,k)}</span></td>)}
            {tab!=='history'&&<><td>{show({[key]:ref?.value},key)}{ref?.n&&<small>{ref.n} 场</small>}</td>
              <td>{gap(x?.[key],ref?.value)}</td></>}
          </tr>;})}</tbody></table>{tab==='history'&&!active.sessions.length&&<p>此范围没有符合条件的场次</p>}</div>}
    <p className="muted">{rhythm?'按首次观测日期归属，每场只计一次，跨午夜不拆场。实际开播时间和未监测时长未知。':fans?'仅比较来源相同且日期相邻的粉丝快照。':daily?'北京时间同日汇总，只显示有记录的日期。指定时段取区间内的完整分钟。':'按软件首次观测时间筛选，非平台开播时间。最近 120 场内选取至多 8 场，最近一场与此前最多 7 场已结束记录比较。'}
      {!fans&&' 仅计算实际覆盖，— 表示无可靠数据。'}{!rhythm&&!!+span&&' 阶段只取完整分钟，接入不足时长的场次跳过。'}</p>
  </section>;
}
