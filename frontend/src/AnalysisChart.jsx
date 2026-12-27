import React,{useEffect,useMemo,useRef,useState} from 'react';
import {echarts} from './chartRuntime.mjs';
import {clock,dateTime,escapeHTML,number} from './formatting.mjs';
import {rankAxisNumber} from './rank-trends.mjs';
import {analyzeSeries} from './analysis-view.mjs';
import {axisLine,chartText,muted,primary,sliderOptions,splitLine,tooltipOptions} from './chart-palette.mjs';

export function AnalysisChart({data,tab,metric}){
  const node=useRef(null),chart=useRef(null),scope=useRef('');
  const {online,extra}=useMemo(()=>analyzeSeries(data,tab,metric),[data,tab,metric]);
  const [selected,setSelected]=useState({});
  const legend=[{name:'在线人数',type:'line',color:primary,data:online},...extra];
  useEffect(()=>{
    const instance=echarts.init(node.current);
    chart.current=instance;
    const resize=new ResizeObserver(()=>instance.resize());
    resize.observe(node.current);
    return()=>{resize.disconnect();instance.dispose();chart.current=null;};
  },[]);
  useEffect(()=>{
    const next=`${data.room_id}:${data.from}:${data.to}:${data.selected_pk?.battle_id||''}`;
    const reset=scope.current!==next;scope.current=next;
    const intervals=data.pk.filter(round=>round.start&&round.end&&round.start<round.end&&round.end>data.from&&round.start<data.to);
    const focus=data.selected_pk?.battle_id;
    const areas=intervals.map(round=>[{xAxis:Math.max(round.start,data.from)*1000,
      itemStyle:{color:round.battle_id===focus?'rgba(110,67,198,.15)':'rgba(110,67,198,.06)'}},{xAxis:Math.min(round.end,data.to)*1000}]);
    const lines=data.pk.filter(round=>!focus||round.battle_id===focus).flatMap(round=>[
      {at:round.start,name:'PK 开始'},{at:round.end,name:'PK 结束'}]).filter(point=>point.at!=null&&point.at>=data.from&&point.at<data.to)
      .map(point=>({xAxis:point.at*1000,name:point.name}));
    const axis=index=>({type:'time',gridIndex:index,min:data.from*1000,max:data.to*1000,
      axisLabel:{show:index===1,color:muted,hideOverlap:true,formatter:at=>
        data.to-data.from>86400?dateTime(at/1000).slice(5,-3):clock(at/1000).slice(0,data.to-data.from<300?8:5)},
      axisLine,axisPointer:{show:true,snap:false}});
    const yAxis=index=>({type:'value',gridIndex:index,scale:true,minInterval:1,splitNumber:3,
      axisLabel:{color:muted,formatter:rankAxisNumber,hideOverlap:true},splitLine});
    chart.current?.setOption({
      animation:false,textStyle:chartText,
      legend:{show:false,selected:Object.fromEntries(['在线人数',...extra.map(s=>s.name)].map(name=>[name,selected[name]!==false]))},
      grid:[{left:60,right:24,top:25,height:'34%'},{left:60,right:24,top:'51%',bottom:58}],
      xAxis:[axis(0),axis(1)],yAxis:[yAxis(0),yAxis(1)],axisPointer:{link:[{xAxisIndex:[0,1]}]},
      dataZoom:[{...sliderOptions(),bottom:7,height:21,xAxisIndex:[0,1],filterMode:'none',...(reset?{start:0,end:100}:{})}],
      tooltip:{...tooltipOptions(),className:'analysis-chart-tooltip',trigger:'axis',formatter(params){
          const readings=params.filter(item=>item.value?.[1]!=null);
          return readings.map(item=>{
            const [at,value,grain,bin]=item.value;
            const stamp=bin!=null?`${dateTime(bin)} – ${clock(bin+grain)}`:dateTime(at/1000);
            return `<div>${item.marker}${escapeHTML(item.seriesName)} <strong>${number(value)}</strong><br><small style="font-size:12px;color:${muted}">${escapeHTML(stamp)}${grain?` · ${grain} 秒粒度`:''}</small></div>`;
          }).join('');
        }},
      series:[{id:'analysis-online',name:'在线人数',type:'line',data:online,showSymbol:online.length===1,
        connectNulls:false,itemStyle:{color:primary},lineStyle:{width:2.5},
        markArea:{silent:true,data:areas},markLine:{silent:true,symbol:'none',data:lines,
          lineStyle:{color:'#7955bd',type:'dashed'},label:{show:!!focus||lines.length<=2,formatter:'{b}',color:'#6336af',fontSize:12,position:'end'}}},
      ...extra.map(s=>({id:s.name,name:s.name,type:s.type,data:s.data,xAxisIndex:1,yAxisIndex:1,
        showSymbol:s.showSymbol??s.data.length===1,symbolSize:4,connectNulls:false,
        barMaxWidth:16,itemStyle:{color:s.color},lineStyle:{width:2.4},emphasis:{focus:'series'}}))]
    },{replaceMerge:['series','xAxis','yAxis',...(reset?['dataZoom']:[])]});
  },[data,online,extra,selected]);
  return <figure className="analysis-figure">
    <figcaption className="analysis-legend">
      {legend.map(series=><button key={series.name} type="button" aria-pressed={selected[series.name]!==false}
        onClick={()=>setSelected(prev=>({...prev,[series.name]:prev[series.name]===false}))}>
        <i aria-hidden="true" className={series.type} style={{backgroundColor:series.color}}/>
        {series.name}{!series.data.some(point=>point[1]!=null)&&'（暂无观测）'}
      </button>)}
      <button type="button" className="analysis-reset" onClick={()=>{
        chart.current?.dispatchAction({type:'dataZoom',start:0,end:100});setSelected({});
      }}>重置视图</button>
    </figcaption>
    <div ref={node} className="analysis-plot" role="img" aria-label="直播分析双图时间轴"/>
  </figure>;
}
