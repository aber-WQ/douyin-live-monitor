import React, { useEffect, useMemo, useRef, useState } from 'react';
import {echarts} from './chartRuntime.mjs';
import {axisLine,chartText,ink,muted,palette,sliderOptions,splitLine,tooltipOptions} from './chart-palette.mjs';
import { nearestTrendPoint,trendPoints,trendTooltipRows,trendRequest,trendView,canReconnectGifts } from './monitoring.mjs';
import './monitoring.css';
import {trendStyles,trendDifferences} from './trend-style.mjs';
import {countAxisNumber,clock,dateTime,escapeHTML as escape} from './formatting.mjs';
import {placeGrowthLabels,rankAxisNumber} from './rank-trends.mjs';

const timeText = value => value ? clock(value) : '尚未收到';
const emptyTrend={series:[],bucket_seconds:30};

export function MessageFreshness({ row,api }) {
  const [busy,setBusy]=useState(false),[error,setError]=useState('');
  const d = row.diagnostics;
  if (!d || !row.enabled) return null;
  return <span className="message-freshness">
    <span>最近消息：{timeText(d.last_packet_at)}</span>
    <span>最近标准礼物：{timeText(d.last_gift_message_at)}</span>
    {canReconnectGifts(row)&&api&&<button type="button" className="text-button" disabled={busy} onClick={async()=>{setBusy(true);setError('');try{await api(`/api/streamers/${row.id}/reconnect-gifts`,'POST',{});}catch(e){setError(e.message);}finally{setBusy(false);}}}>{busy?'正在请求恢复…':'重连礼物消息'}</button>}
    {error&&<span role="alert">{error}</span>}
  </span>;
}

export function CollectionDialog({ Modal, settings, api, onClose, onSaved }) {
  const [limit, setLimit] = useState(settings?.max_rooms || 5);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  async function save(event) {
    event.preventDefault(); setBusy(true); setError('');
    try { await api('/api/collection', 'PUT', { max_rooms: Number(limit) }); onSaved('礼物并发保护值已保存'); onClose(); }
    catch (e) { setError(e.message); }
    finally { setBusy(false); }
  }
  return <Modal title="采集设置" onClose={() => !busy && onClose()}>
    <form onSubmit={save} className="collection-form">
      <p className="form-hint">普通监控使用游客公开数据；开启礼物监控后，才按需使用登录账号。</p>
      <label>同时采集保护值<select aria-label="同时采集保护值" value={limit} disabled={busy} onChange={e => setLimit(e.target.value)}>{[1,2,3,4,5].map(n => <option key={n} value={n}>{n} 位主播</option>)}</select></label>
      <p className="form-hint">仅限制登录礼物连接，普通监控不受名额和登录状态限制。超过名额有序等待，不轮流断开正常连接。</p>
      <p className="form-hint">保护值不是平台官方上限。降低时只结束超出名额的礼物连接，普通数据继续更新。</p>
      {error && <p role="alert" className="form-error">{error}</p>}
      <div className="modal-actions"><button type="button" className="secondary" disabled={busy} onClick={onClose}>取消</button><button className="primary" disabled={busy}>{busy ? '正在释放旧连接…' : '应用设置'}</button></div>
    </form>
  </Modal>;
}

export function useHourStart() {
  const [hour,setHour]=useState(()=>Math.floor(Date.now()/3600000)*3600);
  useEffect(()=>{
    let timer;
    const update=()=>{clearTimeout(timer);const now=Date.now();setHour(Math.floor(now/3600000)*3600);timer=setTimeout(update,3600000-now%3600000+50);};
    update();document.addEventListener('visibilitychange',update);
    return()=>{clearTimeout(timer);document.removeEventListener('visibilitychange',update);};
  },[]);
  return hour;
}

export function useTrendHistory(ids,range,hour,enabled=true,shared,roomId=null,immediate=false) {
  const own=useRef(new Map());
  const cache=shared||own.current;
  const [result,setResult]=useState(null);
  const key = ids.join(',');
  const request=range==='session'?{window:'session',hours:1}:trendRequest(range);
  const currentHour=range==='current_hour'?hour:0;
  const scope=`${key}|${range}|${currentHour}${range==='session'?`|${roomId}`:''}`;
  useEffect(() => {
    if(!enabled||!key||ids.length>20)return;
    let disposed=false,timer;
    async function load() {
      if(document.hidden)return;
      let entry=cache.get(scope);
      if(entry?.data&&!disposed)setResult(old=>old===entry?old:entry);
      if(!entry?.pending&&(!entry||Date.now()-entry.at>=15000)){
        const previous=entry;
        const at=Date.now();
        const room=range==='session'?`&room_id=${encodeURIComponent(roomId)}`:'';
        entry={scope,at,pending:fetch(`/api/trends?ids=${encodeURIComponent(key)}&hours=${request.hours}&window=${request.window}${room}`)
          .then(response=>{if(!response.ok)throw new Error('趋势暂时无法读取');return response.json();})
          .then(data=>({scope,data,at,error:''}),error=>({scope,data:previous?.data,at,error:error.message}))
          .then(next=>{if(cache.get(scope)===entry)cache.set(scope,next);return next;})};
        cache.delete(scope);cache.set(scope,entry);
        while(cache.size>24)cache.delete(cache.keys().next().value);
      }
      const next=entry.pending?await entry.pending:entry;
      if(!disposed)setResult(old=>old===next?old:next);
    }
    // Detail opens on a single fixed selection. Debounce only the workbench checkbox changes.
    const initial=setTimeout(()=>{load();timer=setInterval(load,15000);},immediate?0:120);
    document.addEventListener('visibilitychange', load);
    return () => {disposed=true;clearTimeout(initial);clearInterval(timer);document.removeEventListener('visibilitychange',load);};
  }, [key,range,currentHour,enabled,cache,scope,immediate]);
  const visible=result?.scope===scope?result:cache.get(scope);
  return {data:visible?.data||emptyTrend,error:visible?.error||'',loading:enabled&&!!key&&!visible?.data&&!visible?.error,currentHour};
}

const noIntervals=[];
const measurementColor=ink;
export function TrendPlot({ids,metric,range,label,data,error,currentHour,compact=false,rank=false,hiddenIds,growth=noIntervals,focus='',measurement,onPointSelect}) {
  const container = useRef(null),chart = useRef(null),scopeRef=useRef(null);
  const [visible,setVisible]=useState(false);
  const [width,setWidth]=useState(0);
  const view=useMemo(()=>visible?trendView(data,metric,range):null,[visible,data,metric,range,currentHour]);
  const sharedIds=hiddenIds?ids:null;
  const picking=Boolean(onPointSelect);
  useEffect(() => {
    chart.current = echarts.init(container.current);
    const resize = new ResizeObserver(([entry])=>{
      chart.current?.resize();
      if(rank)setWidth(Math.round(entry.contentRect.width));
    }); resize.observe(container.current);
    let inView=false;
    const visibility=()=>setVisible(inView&&!document.hidden);
    const intersection=new IntersectionObserver(([entry])=>{inView=entry.isIntersecting;visibility();});
    intersection.observe(container.current);
    document.addEventListener('visibilitychange',visibility);
    return () => { resize.disconnect();intersection.disconnect();document.removeEventListener('visibilitychange',visibility);chart.current?.dispose(); chart.current = null; };
  }, []);
  useEffect(()=>{
    if(!visible||!onPointSelect)return;
    const instance=chart.current;
    function select(event){
      const pointer=event.event;
      if(!pointer||!instance.containPixel({gridIndex:0},[pointer.offsetX,pointer.offsetY]))return;
      // Polyline clicks provide a series index, while symbol clicks may also provide its id.
      const id=event.seriesId??instance.getModel().getSeriesByIndex(event.seriesIndex)?.id;
      const person=view.series.find(series=>series.id===id);
      if(!person)return;
      const at=instance.convertFromPixel({xAxisIndex:0},pointer.offsetX)/1000;
      const point=nearestTrendPoint(person.points,at);
      if(point?.[metric]!=null)onPointSelect(person,point);
    }
    instance.on('click','series.line',select);
    return ()=>instance.off('click',select);
  },[view,visible,metric,onPointSelect]);
  useEffect(() => {
    if(!visible)return;
    const scope=`${range}:${metric}:${currentHour}`;
    const reset=scopeRef.current!==scope;scopeRef.current=scope;
    const styles=trendStyles(sharedIds||view.series.map(s=>s.id));
    const series=hiddenIds?view.series.filter(s=>styles[s.id]&&!hiddenIds.includes(s.id)):view.series;
    const symbols={solid:'circle',dashed:'diamond',dotted:'triangle'};
    const intervals=new Map(),areas=new Map();
    for(const interval of placeGrowthLabels(growth,metric,view.from,view.to,width||chart.current?.getWidth()||0)){
      const list=intervals.get(interval.id)||[];
      list.push({xAxis:interval.start*1000,label:{show:false}},
        {xAxis:interval.end*1000,name:interval.name,label:interval.label});
      intervals.set(interval.id,list);
      areas.set(interval.id,[[{xAxis:interval.start*1000},{xAxis:interval.end*1000}]]);
    }
    const endpoints=[];
    if(measurement){
      const {id,a,b}=measurement;
      const lines=intervals.get(id)||[];
      for(const [name,point] of [['A',a],['B',b]]){
        if(!point)continue;
        const x=point.at*1000;
        lines.push({name,xAxis:x,lineStyle:{color:measurementColor,type:'solid',width:1.5,opacity:.9},
          label:{position:'insideEndTop',color:measurementColor,show:true,distance:6}});
        endpoints.push({name,coord:[x,point[metric]]});
      }
      intervals.set(id,lines);
      if(b){
        const bands=areas.get(id)||[];
        bands.push([{xAxis:Math.min(a.at,b.at)*1000,itemStyle:{color:measurementColor,opacity:.14}},
          {xAxis:Math.max(a.at,b.at)*1000}]);
        areas.set(id,bands);
      }
    }
    chart.current?.setOption({
      animation: false, color: palette,
      textStyle: chartText,
      legend: { show:!hiddenIds, type: 'scroll',
        data:series.map(s=>({name:s.nickname,icon:symbols[styles[s.id].type],
          textStyle:focus===s.id?{fontWeight:'bold',color:styles[s.id].color}:undefined})), top: 4, left:8,right:8,itemWidth:15,itemHeight:8,textStyle: { color: ink,fontSize:12 } },
      grid: { left: compact?72:96, right: compact?16:28, top: growth.length?72:hiddenIds?13:compact?36:58, bottom:compact?43:64 },
      tooltip: { ...tooltipOptions(compact?12:13),className:'trend-tooltip',trigger:'axis',enterable:!picking,
        formatter: params => {
          const entries = Array.isArray(params) ? params : [params];
          const at = Number(entries[0]?.axisValue ?? entries[0]?.value?.[0])/1000;
          if (!Number.isFinite(at)) return '';
          const rows = trendDifferences(trendTooltipRows(series, metric, at, data.bucket_seconds, rank ? .001 : undefined));
          const height=Math.min(260,Math.max(48,(chart.current?.getHeight()||310)-48));
          const base=rows[0]?.reference;
          const comparison=base&&rows.length>1?` · 较${escape(base)}`:'';
          return `<div style="max-height:${height+18}px;overflow-y:auto"><div style="color:${muted};font-size:12px">${escape(dateTime(at))}${comparison}</div>` +
            rows.map(r => {
              const value=r.approximateLabel?`约 ${escape(r.approximateLabel)}`:r.value==null?'—':Number(r.value).toLocaleString('zh-CN');
              const time=r.at==null||r.at===at?'':escape(timeText(r.at));
              const difference=rows.length===1?'':r.approximateLabel?'平台约数':r.difference==null?'无同刻差值':
                `${r.difference>0?'+':''}${r.difference.toLocaleString('zh-CN')}`;
              const note=[time,difference].filter(Boolean).join(' · ');
              return `<div style="font-weight:${r.id===focus?700:400};display:flex;gap:10px;justify-content:space-between;padding-top:4px"><span style="min-width:0"><span style="color:${styles[r.id].color}">●</span> ${escape(r.name)}</span><span style="text-align:right"><strong style="white-space:nowrap">${value}</strong> <small style="font-size:12px;color:${muted}">${note}</small></span></div>`;
            }).join('') + '</div>';
        } },
      xAxis: { type: 'time', min: view.from * 1000, max: view.to * 1000,
        axisLabel: { color:muted,hideOverlap:true,formatter: v => new Date(v).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', ...(view.to-view.from <= 21600 ? { hour:'2-digit',minute:'2-digit',...(view.to-view.from<600?{second:'2-digit'}:{}),hour12:false } : { month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false }) }) }, axisLine },
      yAxis: { type: 'value', scale:true,minInterval: 1,splitNumber:compact?4:6,axisLabel: { color:muted,hideOverlap:true,formatter: rank?rankAxisNumber:compact?countAxisNumber:v=>Number(v).toLocaleString('zh-CN') }, splitLine },
      dataZoom: [{...sliderOptions(),...(reset?{start:0,end:100}:{}),bottom: 4, height: compact?14:18 }],
      series: series.map(s => {
        const points=trendPoints(s.points,metric,data.bucket_seconds);
        const last=points.at(-1);
        const highlight=focus===s.id;
        const symbol=symbols[styles[s.id].type];
        const end=last?.[1]!=null?{coord:last,symbol,symbolSize:highlight?10:6,label:{show:false},
          itemStyle:{color:styles[s.id].color,borderWidth:1,borderColor:'#fff'}}:null;
        return { id: s.id, name: s.nickname, type: 'line', showSymbol: s.points.filter(p=>p[metric]!=null).length===1,symbolSize:5,connectNulls: false,
        data:points,symbol,z:highlight?6:3,
        markPoint:{silent:true,symbol:'circle',symbolSize:10,
          data:s.id===measurement?.id?endpoints:end?[end]:[],
          label:{show:false},itemStyle:{color:measurementColor,borderColor:'#fff',borderWidth:2}},
        itemStyle:{color:styles[s.id].color},
        lineStyle:rank?{...styles[s.id],width:highlight?4.2:2.9,opacity:focus&&!highlight ? .82 : 1}:styles[s.id],
        emphasis:{focus:'series',lineStyle:{width:rank?4.8:4}},
        ...(rank?{triggerEvent:'line',blur:{lineStyle:{opacity:.46},itemStyle:{opacity:.55}},
          markArea:{silent:true,data:areas.get(s.id)||[],itemStyle:{color:styles[s.id].color,opacity:.11}},
          markLine:{silent:true,symbol:['none','none'],precision:6,data:intervals.get(s.id)||[],
          lineStyle:{color:styles[s.id].color,width:1,type:'dashed',opacity:.7},
          label:{color:styles[s.id].color,position:'end',rotate:0,backgroundColor:'#fff',padding:[1,4],
            fontSize:11,fontWeight:600,show:true,formatter:'{b}'}}}:{}) };})
    }, { replaceMerge: ['series','xAxis','yAxis',...(reset?['dataZoom']:[])] });
  }, [view,data,metric,range,currentHour,compact,visible,rank,growth,focus,width,measurement,picking,hiddenIds,sharedIds]);
  const allHidden=hiddenIds&&ids.length>0&&hiddenIds.length===ids.length;
  const hasData = view?.series.some(s => (!hiddenIds||(!hiddenIds.includes(s.id)&&ids.includes(s.id)))&&s.points.some(p => p[metric] != null));
  return <div className="chart-wrap hourly-trend">
    <div ref={container} className={`comparison-chart${picking?' is-measuring':''}`} role="img" aria-label={`${label}折线图`} />
    {(!hasData || error) && <div className="chart-empty"><span>{error || (allHidden?'曲线均已隐藏，点击上方图例恢复':ids.length > 20 ? '请勾选不超过 20 位主播查看趋势' : !ids.length ? '勾选主播后查看趋势' : rank?'尚无有效榜单采样':'尚无精确采样，采集后自动显示')}</span></div>}
    {!compact&&!rank&&<p className="trend-caption">每 15 秒读取本地历史 · 北京时间 · {range==='current_hour'?'本小时整点重置':'所选历史范围'} · 悬停显示全部所选主播 · 缺失区间留空</p>}
  </div>;
}
