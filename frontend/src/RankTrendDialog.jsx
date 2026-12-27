import React,{useEffect,useMemo,useState} from 'react';
import {clock,dateTime,number} from './formatting.mjs';
import {signedGap} from './monitoring.mjs';
import {RankReading} from './MonitorValues.jsx';
import {TrendPlot,useHourStart} from './MonitoringTools.jsx';
import {rankReading,storedRankReading} from './rank-reading.mjs';
import {approximateGrowthAmount,growthAmount,growthDuration,largestGrowth,measureRankInterval,mergeRankBuckets,rankAxisNumber,rankCursor,rankGrowthRateText,rankMetricSeries,shownGrowth,topRankPeople,validAnchor} from './rank-trends.mjs';
import {trendStyles} from './trend-style.mjs';
import './rank-trends.css';

const metrics={popularity:'人气值',supporters:'助力人数'};
const empty=[];
const limit=20;

function useRankHistory(ids,hour,current){
  const key=[...ids].sort().join(',');
  const [state,setState]=useState({});
  useEffect(()=>{
    let history,timer,active;
    let disposed=false;
    async function read(){
      if(document.hidden||active||disposed)return;
      clearTimeout(timer);
      const params=new URLSearchParams({ids:key,hour:String(hour)});
      const cursor=rankCursor(history);
      if(cursor)params.set('after',String(cursor));
      const controller=new AbortController();
      active=controller;
      const deadline=setTimeout(()=>controller.abort(),12000);
      try{
        const response=await fetch('/api/rank-trends?'+params,{signal:controller.signal});
        if(!response.ok)throw new Error('本地榜单历史暂时无法读取');
        const result=await response.json();
        if(!disposed&&result.hour_start===hour){
          history=mergeRankBuckets(history,result);
          setState({history,hour,key});
        }
      }catch{
        if(!disposed)setState({history,hour,key,error:'本地榜单历史暂时无法读取'});
      }finally{
        clearTimeout(deadline);
        active=null;
        if(!disposed&&current)timer=setTimeout(read,10000);
      }
    }
    timer=setTimeout(read,100);
    document.addEventListener('visibilitychange',read);
    return ()=>{
      disposed=true;
      active?.abort();
      clearTimeout(timer);
      document.removeEventListener('visibilitychange',read);
    };
  },[key,hour,current]);
  return state.hour===hour?state:{};
}

function GrowthDetails({intervals,styles,metric,focused,onFocus}){
  if(!intervals.length)return null;
  const unit=metric==='supporters'?' 人':'';
  return <section className="rank-growth-details" aria-label="增长区间明细">
    <h3>增长区间 <small>{intervals.length} 个</small></h3>
    <div className="rank-growth-scroll"><table><thead><tr><th>主播</th><th>北京时间</th><th>用时</th>
      <th>观测前 → 后</th><th>增长量</th><th>平均速度</th></tr></thead>
      <tbody>{intervals.map(event=>{
        const before=event.beforeLabel?`约 ${event.beforeLabel}`:number(event.before)+unit;
        const after=event.afterLabel?`约 ${event.afterLabel}`:number(event.after)+unit;
        const gain=event.quantum?approximateGrowthAmount(event.gain,event.quantum):'+'+growthAmount(event.gain);
        const speed=rankGrowthRateText(event.speed,metric,{approximate:Boolean(event.quantum)});
        return <tr key={event.id+':'+event.start} aria-current={focused===event.id} style={{'--curve':styles[event.id].color}}>
          <th scope="row"><button className="curve-key" onClick={()=>onFocus(event.id)}>{event.name}</button></th><td data-label="北京时间">{clock(event.start)}–{clock(event.end)}</td>
          <td data-label="用时">{growthDuration(event.seconds)}</td><td data-label="观测前 → 后">{before} → {after}</td>
          <td data-label="增长量" title={event.quantum?'按平台约数计算':number(event.gain)+unit}>{gain}{unit}</td>
          <td data-label="平均速度">{speed}</td>
        </tr>;
      })}</tbody></table></div>
  </section>;
}

function measurementTime(at){
  const ms=Math.round(at*1000),fraction=ms%1000;
  return clock(Math.floor(ms/1000))+(fraction?'.'+String(fraction).padStart(3,'0'):'');
}

function MeasurementDetails({measurement,result,metric,notice,onClear,onRetryEnd}){
  const a=measurement?.a,b=measurement?.b;
  const unit=metric==='supporters'?' 人':'';
  const milliseconds=result?Math.round(result.seconds*1000):0;
  const minutes=Math.floor(milliseconds/60000);
  const duration=`${minutes?`${minutes} 分 `:''}${(milliseconds%60000/1000).toLocaleString('zh-CN',{maximumFractionDigits:3})} 秒`;
  const gain=result?.gain;
  const approx=result?.approximate?'约 ':'';
  const gainLabel=gain==null?'—':result.approximate?
    `${approx}${gain>0?'+':gain<0?'−':''}${rankAxisNumber(Math.abs(gain))}${unit}`:
    `${signedGap(gain,unit)}${Math.abs(gain)>=10000?`（${rankAxisNumber(gain)}${unit}）`:''}`;
  const speedLabel=rankGrowthRateText(result?.speed,metric,{approximate:result?.approximate,signed:true});
  const hint=notice||(a?b?'':'点击同一曲线选择 B 点。':'点击曲线选择 A 点。');
  return <section className="rank-measurement" id="rank-interval-measurement" aria-label="区间测量结果">
    <div className="rank-measurement-header">
      <p role="status">{measurement&&<strong>{measurement.nickname} · {metrics[metric]}</strong>}{hint&&<span>{hint}</span>}</p>
      {b&&<button type="button" className="text-button" onClick={onRetryEnd}>重选 B 点</button>}
      {a&&<button type="button" className="text-button" onClick={onClear}>清除测量</button>}
    </div>
    {a&&<dl className="rank-measurement-values" aria-live="polite">
      {[['A',a],['B',b]].map(([letter,point])=>point&&<div key={letter}>
        <dt><b>{letter}</b> <time title={dateTime(point.at)}>{measurementTime(point.at)}</time></dt>
        <dd>{point.approximateLabel?`约 ${point.approximateLabel}`:number(point[metric])+unit}</dd>
      </div>)}
      {result&&<>
        <div><dt>实际用时</dt><dd>{duration}</dd></div>
        <div><dt>净变化</dt><dd className={gain>0?'is-increase':gain<0?'is-decrease':undefined}>{gainLabel}</dd></div>
        <div><dt>平均每秒</dt><dd>{speedLabel}</dd></div>
      </>}
    </dl>}
    {result?.reason&&<p className="rank-measurement-note" role="status">{result.reason}</p>}
    {result?.approximate&&<p className="rank-measurement-note">差值和速度按端点显示的约数估算。</p>}
  </section>;
}

export function RankTrendDialog({Modal,boards,onClose}){
  const currentHour=useHourStart();
  const [historical,setHistorical]=useState(null);
  const current=historical==null||historical.hour<currentHour-86400;
  const hour=current?currentHour:historical.hour;
  const rows=current&&boards?.popularity_hour_start===hour?boards.popularity||empty:empty;
  const live=useMemo(()=>new Map(rows.filter(row=>validAnchor(row.anchor_id)).map(row=>[row.anchor_id,row])),[rows]);
  const quick=useMemo(()=>[...live.values()].filter(row=>Number.isInteger(row.rank)&&row.rank>0).sort((a,b)=>a.rank-b.rank),[live]);
  const [metric,setMetric]=useState('popularity');
  const [mode,setMode]=useState('largest');
  const [focus,setFocus]=useState('auto');
  const [query,setQuery]=useState('');
  const [measuring,setMeasuring]=useState(false);
  const [picked,setPicked]=useState(null);
  const [measureNotice,setMeasureNotice]=useState('');
  // A manual selection stays pinned. Default comparison follows rank changes,
  // while the identity key prevents history refetches for simple rank swaps.
  const [manual,setManual]=useState(null);
  const [top,setTop]=useState(()=>topRankPeople(rows,3));
  useEffect(()=>{
    if(!current||manual!==null)return;
    const next=topRankPeople(rows,3);
    setTop(previous=>previous.length===next.length&&previous.every((person,index)=>
      person.id===next[index].id&&person.nickname===next[index].nickname)?previous:next);
  },[rows,current,manual]);
  const selected=manual??(current?top:historical.selected);
  const ids=useMemo(()=>selected.map(person=>person.id),[selected]);
  const {history,error}=useRankHistory(ids,hour,current);
  const catalog=useMemo(()=>{
    const roster=new Map((history?.anchors||empty).map(person=>[person.id,person]));
    for(const row of quick)roster.set(row.anchor_id,{id:row.anchor_id,nickname:row.nickname});
    for(const person of selected)if(!roster.has(person.id))roster.set(person.id,person);
    return [...roster.values()].sort((a,b)=>(live.get(a.id)?.rank??Infinity)-(live.get(b.id)?.rank??Infinity)||
      (a.rank??Infinity)-(b.rank??Infinity)||a.nickname.localeCompare(b.nickname,'zh-CN'));
  },[history?.anchors,quick,selected,live]);
  const archive=history?.series||empty;
  const series=useMemo(()=>{
    const byId=new Map(archive.map(item=>[item.id,item]));
    return selected.map(person=>rankMetricSeries(byId.get(person.id)||{id:person.id},metric,hour,person.nickname,history?.to));
  },[archive,hour,metric,selected,history?.to]);
  const chart=useMemo(()=>({series,from:hour,to:history?.to,bucket_seconds:10}),[series,hour,history?.to]);
  const measurement=picked?.hour===hour&&picked.metric===metric&&ids.includes(picked.id)?picked:null;
  useEffect(()=>{
    if(picked&&!measurement){
      setPicked(null);
      setMeasureNotice('');
    }
  },[picked,measurement]);
  const measurementResult=useMemo(()=>measurement?.b?measureRankInterval(
    series.find(person=>person.id===measurement.id)?.points||empty,metric,measurement.a,measurement.b):null,[series,metric,measurement]);
  const styles=useMemo(()=>trendStyles(ids),[ids]);
  const leader=quick.find(row=>row.rank===1)?.anchor_id;
  const focusId=focus==='auto'?leader:focus;
  const focused=measurement?.id||(ids.includes(focusId)?focusId:'');
  const explicitFocus=focus==='auto'?'':ids.includes(focus)?focus:'';
  const intervals=useMemo(()=>shownGrowth(series,metric,mode,explicitFocus),[series,metric,mode,explicitFocus]);
  const highlight=useMemo(()=>largestGrowth(intervals),[intervals]);
  const needle=query.trim().toLocaleLowerCase();
  const visible=catalog.filter(person=>person.nickname.toLocaleLowerCase().includes(needle)||person.id.includes(needle));

  function clearMeasurement(){
    setPicked(null);
    setMeasureNotice('');
  }
  function pickPoint(person,point){
    if(measurement&&person.id!==measurement.id){
      setMeasureNotice(`请选择「${measurement.nickname}」曲线上的 B 点。`);
      return;
    }
    if(measurement?.a.at===point.at){
      setMeasureNotice('已选中该观测点，请选择另一处。');
      return;
    }
    setMeasureNotice('');
    // Keep the original timestamp, value and provenance through history refreshes.
    setPicked(measurement?{...measurement,b:{...point}}:{id:person.id,nickname:person.nickname,hour,metric,a:{...point},b:null});
  }
  function emphasize(id){
    if(measurement&&id!==measurement.id){
      setMeasureNotice('已锁定测量主播，清除测量后可切换重点。');
      return;
    }
    setFocus(old=>old===id?'auto':id);
  }
  function chooseTop(count){
    if(count===3)setTop(topRankPeople(quick,count));
    setManual(count===3?null:topRankPeople(quick,count));
  }
  function toggle(person){
    setManual(previous=>{
      const active=previous??selected;
      return active.some(item=>item.id===person.id)?active.filter(item=>item.id!==person.id):
        active.length<limit?[...active,{id:person.id,nickname:person.nickname}]:active;
    });
  }
  return <Modal title="小时榜折线图" icon="graph-up" closeText className="rank-trend-dialog" onClose={onClose}>
    <div className="rank-trend-body">
      <aside className="rank-trend-picker" aria-label="对比主播">
        <div className="rank-trend-pick-heading"><h3>选择主播</h3><span>已选 {selected.length} / {limit}</span></div>
        <input type="search" aria-label="搜索榜单主播" placeholder="搜索主播" value={query} onChange={event=>setQuery(event.target.value)}/>
        <div className="rank-trend-quick">
          {[3,5,10].map(count=><button key={count} type="button" className="secondary" disabled={!quick.length}
            aria-pressed={count===3?current&&manual===null:undefined}
            onClick={()=>chooseTop(count)}>{count===3&&current?'跟随前 3 名':`前 ${count} 名`}</button>)}
          <button type="button" className="text-button" disabled={!selected.length} onClick={()=>setManual([])}>清空</button>
          {current&&manual===null&&<button className="text-button" disabled={!selected.length}
            title="榜单变化时保留当前选择" onClick={()=>setManual([...selected])}>锁定当前</button>}
        </div>
        <div className="rank-trend-roster">
          {visible.map(person=>{
            const checked=ids.includes(person.id);
            const current=live.get(person.id);
            return <label key={person.id} title={person.nickname} aria-current={focused===person.id}>
              <input type="checkbox" checked={checked} disabled={!checked&&ids.length>=limit}
                onChange={()=>toggle(person)} aria-label={person.nickname}/>
              <span className="rank-trend-name">{person.nickname}</span>
              <small>{current?`#${current.rank}`:'本小时上榜'}</small>
            </label>;
          })}
          {!visible.length&&<p className="muted">{catalog.length?'没有匹配的主播':'等待本小时榜单'}</p>}
        </div>
      </aside>
      <div className="rank-trend-content">
        <div className="rank-trend-toolbar">
          <div className="segmented" role="group" aria-label="折线图指标">
            {Object.entries(metrics).map(([key,label])=><button key={key} type="button" className={metric===key?'active':''}
              onClick={()=>setMetric(key)} aria-pressed={metric===key}>{label}</button>)}
          </div>
          <button type="button" className="secondary rank-measurement-toggle" aria-expanded={measuring}
            aria-controls={measuring?'rank-interval-measurement':undefined}
            onClick={()=>{clearMeasurement();setMeasuring(value=>!value);}}>{measuring?'退出测量':'区间测量'}</button>
          <span className="rank-trend-hour">北京时间 {clock(hour)}–{clock(hour+3599)}</span>
          <label>小时<select value={current?'':hour} onChange={event=>setHistorical(event.target.value?{hour:Number(event.target.value),selected}:null)}>
            <option value="">本小时</option>
            {Array.from({length:24},(_,index)=>currentHour-(index+1)*3600).map(at=><option key={at} value={at}>
              {dateTime(at).slice(5,16)} 时</option>)}
          </select></label>
          <label>增长明细<select value={mode} onChange={event=>setMode(event.target.value)}>
            <option value="largest">最大涨幅</option>
            <option value="each">每位最显著</option>
            <option value="top3">TOP 3 区间</option>
            <option value="per3">每位 TOP 3</option>
            <option value="anomaly">异常增长</option>
            <option value="off">关闭</option>
          </select></label>
          <label>重点主播<select disabled={!!measurement} value={measurement?.id??(focus==='auto'?'auto':focused)} onChange={event=>setFocus(event.target.value)}>
            <option value="auto">实时第 1 名（自动）</option>
            <option value="">全部</option>
            {selected.map(person=><option key={person.id} value={person.id}>{person.nickname}</option>)}
          </select></label>
        </div>
        {measuring&&<MeasurementDetails measurement={measurement} result={measurementResult} metric={metric} notice={measureNotice}
          onClear={clearMeasurement} onRetryEnd={()=>{setPicked({...measurement,b:null});setMeasureNotice('');}}/>}
        <TrendPlot ids={ids} metric={metric} range={current?'current_hour':'rank_hour'} label={metrics[metric]} data={chart}
          error={error||''} currentHour={hour} rank growth={highlight} focus={focused} measurement={measurement}
          onPointSelect={measuring&&!measurement?.b?pickPoint:undefined}/>
        {metric==='supporters'&&series.some(person=>person.points.some(point=>point.approximateLabel))&&
          <p className="rank-trend-precision">带「约」的读数及增长区间使用平台的万位约数。</p>}
        {!!series.length&&<section className="rank-current-values" aria-label={`${current?'当前':'所选小时末次'}${metrics[metric]}`}>
          <h3>{current?'当前':'所选小时末次'}{metrics[metric]} <small>点击主播名突出曲线</small></h3>
          <ul>{series.map(person=>{
            const row=live.get(person.id);
            const liveReading=rankReading(row,metric,metric==='popularity'?'value':metric);
            const reading=liveReading.kind==='unknown'&&person.last?storedRankReading(person.last,metric,current):liveReading;
            return <li key={person.id} aria-current={focused===person.id?'true':undefined}
              style={{'--curve':styles[person.id].color}}>
              <button className="rank-trend-name curve-key" aria-pressed={focused===person.id} onClick={()=>emphasize(person.id)}
                title={person.nickname+' · 点击设为重点，再点恢复自动'}>{person.nickname}</button>
              <RankReading reading={reading}/>
            </li>;
          })}</ul>
        </section>}
        <GrowthDetails intervals={intervals} styles={styles} metric={metric} focused={focused} onFocus={emphasize}/>
      </div>
    </div>
  </Modal>;
}
