import React, {useEffect,useMemo,useState} from 'react';
import {ThreeTrendCharts} from './TrendDashboard.jsx';
import {ComparisonChart} from './Charts.jsx';
import {Icon} from './MonitorValues.jsx';
import {METRICS} from './formatting.mjs';

const shortWorkspace='(max-height: 700px)';
export function WorkbenchTrends({layout,update,customLayout,page,chartIds,currentRows,openDrawer,epoch,cache}){
  const [metric,setMetric]=useState('online');
  const [multi,setMulti]=useState(false);
  const docked=layout.mode==='combined';
  const single=docked&&!multi&&layout.chartType==='line';
  const [short,setShort]=useState(()=>matchMedia(shortWorkspace).matches);
  useEffect(()=>{
    const viewport=matchMedia(shortWorkspace);
    const adjust=()=>setShort(viewport.matches);
    viewport.addEventListener('change',adjust);
    return()=>viewport.removeEventListener('change',adjust);
  },[]);
  const chartRows=useMemo(()=>currentRows.filter(row=>chartIds.includes(row.id)),[currentRows,chartIds]);
  const foldKey=layout.mode==='focus'?'focusCharts':'charts';
  const chartsFolded=layout.collapsed[foldKey]||(!customLayout&&((!docked&&short)||!currentRows.length));
  const chartVisible=page==='monitor'&&layout.mode!=='boards'&&!chartsFolded;
  function activate(id){
    if(id!=='all')setMetric(id);
    setMulti(id==='all');
    if(layout.chartType!=='line')update({chartType:'line'});
  }
  return (
        <section className="panel workbench-panel workbench-chart-area" hidden={page!=='monitor'||layout.mode==='boards'} aria-label="工作台趋势">
          <div className="workbench-panel-heading trend-toolbar">
            <h2><Icon name="activity"/> 主播趋势</h2><span className="muted">已选 {chartIds.length} / 20</span>
            {chartVisible&&docked&&<button className="desk-compare" aria-pressed={layout.chartType==='bar'} onClick={()=>update({chartType:layout.chartType==='bar'?'line':'bar'})}>
              <Icon name={layout.chartType==='bar'?'graph-up':'bar-chart'}/>{layout.chartType==='bar'?'看趋势':'柱状对比'}</button>}
            {chartVisible&&!docked&&<div className="segmented chart-choice" role="group" aria-label="图表类型">
              <button aria-pressed={layout.chartType==='line'} className={layout.chartType==='line'?'active':''} onClick={()=>update({chartType:'line'})}>三项趋势</button>
              <button aria-pressed={layout.chartType==='bar'} className={layout.chartType==='bar'?'active':''} onClick={()=>update({chartType:'bar'})}>柱状对比</button>
            </div>}
            <button className="text-button push-right" aria-expanded={!chartsFolded}
              onClick={()=>update(old=>({collapsed:{...old.collapsed,[foldKey]:!chartsFolded}}))}>{chartsFolded?'展开趋势':'折叠趋势'}</button>
          </div>
          {chartVisible&&layout.chartType==='bar'&&<>
            <div className="workbench-filters segmented" role="group" aria-label="对比指标">{Object.entries(METRICS).map(([key,value])=>
              <button key={key} className={metric===key?'active':''} onClick={()=>setMetric(key)} aria-pressed={metric===key}>{value.label}</button>)}</div>
            <ComparisonChart rows={chartRows.filter(row=>row.enabled)} metric={metric} onOpen={openDrawer}/>
          </>}
          {chartVisible&&docked&&layout.chartType==='line'&&<div className="desk-tabs metric-choices" role="group" aria-label="选择对比趋势">
            {[['online','在线人数'],['popularity','小时人气'],['supporters','助力人数'],['all','三图']].map(([id,name])=>
              <button key={id} aria-pressed={multi?id==='all':id===metric} onClick={()=>activate(id)}>{name}</button>)}
          </div>}
          <ThreeTrendCharts metricOnly={single?metric:null} ids={chartIds} rows={chartRows} epoch={epoch} ranges={layout.ranges} cache={cache}
            visible={chartVisible&&layout.chartType==='line'} layout={layout} update={update}
            onRangeChange={(key,value)=>update(old=>({ranges:{...old.ranges,[key]:value}}))}/>
        </section>
  );
}
