import React,{useEffect,useMemo,useState} from 'react';
import {trendStyles} from './trend-style.mjs';
import {METRICS} from './formatting.mjs';
import {trendQueries} from './monitoring.mjs';
import {useHourStart,useTrendHistory,TrendPlot} from './MonitoringTools.jsx';
import {advanceLiveTrends,mergeLiveTrends} from './live-trends.mjs';
import {ResizeGrip} from './WorkbenchPreferences.jsx';

const order={popularity:0,supporters:1,online:2};
const rangesList=[['current_hour','本小时'],['15m','最近 15 分钟'],['30m','最近 30 分钟'],['1','最近 1 小时'],['6','最近 6 小时'],['24','最近 24 小时'],['168','保留期内 7 天']];

function LivePlot({live,metric,range,...props}){
  const data=useMemo(()=>mergeLiveTrends(props.data,live,metric,range),[props.data,live.revision,metric,range]);
  return <TrendPlot {...props} data={data} metric={metric} range={range}/>;
}

function SharedTrendGroup({ids,metricOnly,spec,hidden,ranges,hour,onRangeChange,live,visible,cache,layout,update}){
  const metrics=metricOnly?spec.metrics.filter(id=>id===metricOnly):spec.metrics;
  const history=useTrendHistory(ids,spec.range,hour,visible&&metrics.some(metric=>metricOnly||!layout.collapsed[metric]),cache);
  if(!visible)return null;
  return <>{metrics.map(metric=><section key={metric} className="trend-card" style={{order:order[metric]}} aria-label={`${METRICS[metric].label}趋势面板`}>
    <div className={metricOnly?"trend-card-heading one-range":"trend-card-heading"}>
      <h3>{METRICS[metric].label}</h3>
      <select aria-label={`${METRICS[metric].label}趋势时间范围`} value={ranges[metric]} onChange={e=>onRangeChange(metric,e.target.value)}>
        {rangesList.map(([value,label])=><option key={value} value={value}>{label}</option>)}
      </select>
      {!metricOnly&&<button type="button" className="text-button" aria-label={`${layout.collapsed[metric]?'展开':'折叠'}${METRICS[metric].label}趋势`}
        aria-expanded={!layout.collapsed[metric]} onClick={()=>update(old=>({collapsed:{...old.collapsed,[metric]:!old.collapsed[metric]}}))}>
        {layout.collapsed[metric]?'展开':'折叠'}</button>}
    </div>
    {(metricOnly||!layout.collapsed[metric])&&<><div className="workbench-trend-height" style={layout.heights[metric]?{height:layout.heights[metric]}:undefined}>
      <LivePlot live={live} hiddenIds={hidden} ids={ids} metric={metric} range={ranges[metric]} label={METRICS[metric].label} compact {...history}/>
    </div><ResizeGrip label={`调整${METRICS[metric].label}图表高度`} min={130} max={460} measure={element=>Math.round(element.previousElementSibling.clientHeight)}
      onChange={value=>update(old=>({heights:{...old.heights,[metric]:value}}))}/></>}
  </section>)}</>;
}

export function ThreeTrendCharts({ids,metricOnly,ranges,onRangeChange,rows=[],epoch,visible,layout,update,cache}){
  const hour=useHourStart();
  const [muted,setMuted]=useState([]);
  const styles=useMemo(()=>trendStyles(ids),[ids]);
  const hidden=useMemo(()=>muted.filter(id=>ids.includes(id)),[ids,muted]);
  const [live,setLive]=useState({epoch,series:{},revision:0});
  useEffect(()=>{setMuted(old=>old.some(id=>!ids.includes(id))?old.filter(id=>ids.includes(id)):old);},[ids]);
  const shown=visible&&(Boolean(metricOnly)||Object.keys(order).some(metric=>!layout.collapsed[metric]));
  const key=shown?JSON.stringify(rows.map(r=>[r.id,r.enabled,r.room_id,r.hour_start,r.nickname,r.popularity,r.supporters,
    r.popularity_value_at,r.supporters_at,r.popularity_approx_at,r.supporters_approx_at,r.popularity_at])):'';
  useEffect(()=>{if(shown)setLive(old=>advanceLiveTrends(old,rows,epoch));},[key,epoch,hour,shown]);
  if(!visible)return null;
  return <>
  {shown&&ids.length>0&&<div className="shared-legend" role="group" aria-label="三图联动图例">
    {ids.map(id=>{
      const name=rows.find(r=>r.id===id)?.nickname;
      const style=styles[id],active=!hidden.includes(id);
      return <button key={id} type="button" style={{'--curve':style.color,'--stroke':style.type}}
        aria-pressed={active} title={`${name} · 点击在三张图中${active?'隐藏':'显示'}`}
        onClick={()=>setMuted(active?[...hidden,id]:hidden.filter(key=>key!==id))}>
        <i aria-hidden="true"/><span>{name}</span>
      </button>;
    })}
    {hidden.length>0&&<button className="restore-curves" onClick={()=>setMuted([])}>全部显示</button>}
  </div>}
  <div className="trend-grid workbench-trends" role="group" aria-label="三项主播趋势">
    {trendQueries(ranges).map(spec=><SharedTrendGroup metricOnly={metricOnly} hidden={hidden} key={spec.key} ids={ids} spec={spec} ranges={ranges} hour={hour} live={live} onRangeChange={onRangeChange}
      visible={visible} cache={cache} layout={layout} update={update}/>)}
  </div></>;
}
