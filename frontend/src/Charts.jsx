import React, {memo, useEffect, useRef, useState} from "react";
import {echarts} from './chartRuntime.mjs';
import {accent,axisLine,chartText,ink,muted,negative,positive,primary,sliderOptions,splitLine,tooltipOptions} from './chart-palette.mjs';
import {useReducedMotion} from "./WorkflowTools.jsx";
import {METRICS, number, compact, countAxisNumber, trendTick, dateTime, escapeHTML} from "./formatting.mjs";

export function ComparisonChart({ rows, metric, onOpen }) {
  const reducedMotion=useReducedMotion();
  const seriesKey = JSON.stringify(rows.map(row => [row.id,row.nickname,row[metric],row[METRICS[metric].delta]]));
  const container = useRef(null);
  const chart = useRef(null);
  const [space,setSpace] = useState(0);
  const scope = useRef('');
  const callback = useRef(onOpen);
  callback.current = onOpen;
  useEffect(() => {
    chart.current = echarts.init(container.current, null, {
      renderer: "canvas",
    });
    chart.current.on(
      "click",
      (p) => p.data?.streamerId && callback.current(p.data.streamerId),
    );
    const observer = new ResizeObserver(([entry]) => {
      chart.current?.resize();
      setSpace(Math.round(entry.contentRect.width));
    });
    observer.observe(container.current);
    return () => {
      observer.disconnect();
      chart.current?.dispose();
      chart.current = null;
    };
  }, []);
  useEffect(() => {
    const entries = rows
      .filter((row) => row[metric] != null)
      .sort((a, b) => b[metric] - a[metric]);
    const inner = Math.max(150, (space || container.current.clientWidth) - 80);
    const visible = Math.max(2,Math.min(12,Math.floor(inner/68)));
    const zoom = entries.length > visible;
    const band = inner / Math.max(1,Math.min(entries.length,visible));
    const small = band < 110;
    const labelWidth = Math.min(160,band - 8);
    const next = JSON.stringify([metric,visible,rows.map(row=>row.id),entries.length]);
    const reset = next!==scope.current;
    scope.current = next;
    const span = zoom ? 100*(visible-1)/(entries.length-1) : 100;
    const windowOptions = {xAxisIndex:0,maxSpan:span,...(reset?{start:0,end:span}:{})};
    const definition = METRICS[metric];
    chart.current?.setOption(
      {
        animation:!reducedMotion,
        animationDuration: 550,
        animationDurationUpdate: 700,
        textStyle: chartText,
        grid: { top: small ? 33 : 49, right: 16, bottom: zoom ? 53 : 30, left: 76 },
        tooltip: {
          ...tooltipOptions(),
          trigger: "item",
          formatter: p => {
            const delta=p.data.delta;
            const change=delta==null?'':`<br>变化　${delta>0?'+':''}${number(delta)}${definition.unit}`;
            return `${escapeHTML(p.name)}<br>${definition.label}　<strong>${number(p.value)}${definition.unit}</strong>${change}`;
          },
        },
        xAxis: {
          type: "category",
          data: entries.map((row) => row.nickname),
          axisLine,
          axisTick: { show: false },
          axisLabel: {
            color: ink,
            fontSize: small ? 12 : 14,
            margin: 9,
            overflow: "truncate",
            width: labelWidth,
            interval: 0,
          },
        },
        yAxis: {
          type: "value",
          splitNumber: 4,
          minInterval: 1,
          axisLabel: { color: muted, hideOverlap:true, fontSize: 12, formatter: countAxisNumber },
          splitLine,
        },
        dataZoom: zoom ? [
          {type:'inside',...windowOptions},
          {...sliderOptions(),...windowOptions,bottom:5,height:14,showDetail:false},
        ] : [],
        series: [
          {
            id: "live-values",
            type: "bar",
            barWidth: "55%",
            barMaxWidth: 86,
            data: entries.map((row, i) => ({
              name: row.nickname,
              id: row.id,
              streamerId: row.id,
              value: row[metric],
              delta: row[definition.delta],
              itemStyle: {
                color: i===0 ? primary : '#80a2ed',
                borderRadius:[4,4,0,0],
              },
              label: {
                show: true,
                position: "top",
                distance: 7,
                formatter: () => {
                  const delta = row[definition.delta];
                  const change =
                    small || delta == null || delta === 0
                      ? ""
                      : `\n{${delta > 0 ? "up" : "down"}|${delta > 0 ? "↑" : "↓"} ${number(Math.abs(delta))}}`;
                  return `{value|${compact(row[metric])}}${change}`;
                },
                rich: {
                  value: {
                    fontSize: small ? 12 : 16,
                    color: ink,
                    fontWeight: 700,
                  },
                  up: {
                    color: positive,
                    fontSize: 13,
                    fontWeight: 600,
                  },
                  down: {
                    color: negative,
                    fontSize: 13,
                    fontWeight: 600,
                  },
                },
              },
            })),
          },
        ],
      },
      { replaceMerge: reset?["series","dataZoom"]:["series"] },
    );
  }, [seriesKey, metric,reducedMotion,space]);
  const valid = rows.some((row) => row[metric] != null);
  return (
    <div className="chart-wrap">
      <div
        ref={container}
        className="comparison-chart"
        aria-label="关注主播实时数据柱状图"
      />
      {!valid && (
        <div className="chart-empty">
          <i className="bi bi-bar-chart" aria-hidden="true" />
          <span>
            {rows.length
              ? "正在等待可用数据"
              : "添加主播后，在这里查看实时对比"}
          </span>
        </div>
      )}
    </div>
  );
}

export const TrendChart=memo(function TrendChart({ plot, metric, from, to }) {
  const container = useRef(null);
  const instance=useRef(null);
  useEffect(() => {
    instance.current=echarts.init(container.current);
    const observer=new ResizeObserver(()=>instance.current?.resize());observer.observe(container.current);
    return()=>{observer.disconnect();instance.current?.dispose();instance.current=null;};
  },[]);
  useEffect(()=>{
    const marks=[];
    const start=from?from*1000:plot.line[0][0], end=to?to*1000:plot.line.at(-1)[0];
    const span=(end-start)/1000;
    if(plot.peak){
      const fraction=end>start?(plot.peak[0]-start)/(end-start):.5;
      marks.push({coord:[Math.round(plot.peak[0]),plot.peak[1]],value:plot.peak[1],label:{align:fraction>.75?'right':fraction<.25?'left':'center'}});
    }
    if(plot.last && plot.peak!==plot.last)marks.push({coord:[Math.round(plot.last[0]),plot.last[1]], symbolSize:8, label:{show:false}, itemStyle:{color:primary}});
    instance.current?.setOption({
      animation:false,textStyle:chartText,
      grid: { left: 76, right: span>=86400?47:34, top: 31, bottom: 28 },
      tooltip: { ...tooltipOptions(), trigger:"axis",
        formatter: entries=>{
          const value=entries[0]?.value;
          if(!value)return '';
          return `${dateTime(value[0]/1000)}<br>${METRICS[metric].label}　${number(value[1])}`;
        } },
      xAxis: {
        type: "time",
        min: from ? from * 1000 : null, max: to ? to * 1000 : null,
        minInterval: span < 900 ? 1000 : 60000,
        axisLabel: {
          color: muted,
          hideOverlap: true,
          formatter: v => trendTick(v,span),
        },
        axisLine,
      },
      yAxis: {
        type: "value",
        scale:true,
        minInterval: 1,
        axisLabel: { color: muted, hideOverlap:true,formatter: countAxisNumber },
        splitLine,
      },
      series: [
        {
          type: "line",
          showSymbol: false,
          connectNulls: false,
          data: plot.line,
          itemStyle:{color:primary},
          lineStyle: { color: primary, width: 2.6 },
          areaStyle: { color: primary, opacity: 0.08 },
          markPoint:{data:marks,symbol:'circle',symbolSize:10,tooltip:{show:false},itemStyle:{color:accent,borderColor:'#fff',borderWidth:1.5},
            label:{show:true,position:'top',backgroundColor:'#fff',color:accent,fontSize:12,fontWeight:600,formatter:p=>`峰值 ${number(p.value)}`}},
        },
      ],
    });
  }, [plot,metric,from,to]);
  return <div ref={container} className="trend-chart" role="img" aria-label={`${METRICS[metric].label}趋势`} />;
});

