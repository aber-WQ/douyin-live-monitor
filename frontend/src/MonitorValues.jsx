import React,{useEffect,useState} from 'react';
import {compact,clock,dateTime,METRICS,number} from './formatting.mjs';
import {gapNumber,metricStale,onlineReading} from './monitoring.mjs';
import {GrowthValue} from './GrowthValue.jsx';
import {rankReading} from './rank-reading.mjs';

export function Icon({ name }) {
  return <i className={`bi bi-${name}`} aria-hidden="true" />;
}
export function Avatar({ src, name, small = false }) {
  const [failed, setFailed] = useState(false);
  useEffect(() => setFailed(false), [src]);
  return (
    <span className={`avatar ${small ? "small" : ""}`}>
      {src && !failed ? (
        <img src={src} alt={`${name}头像`} loading="lazy" decoding="async" onError={() => setFailed(true)} />
      ) : (
        <Icon name="person-fill" />
      )}
    </span>
  );
}
export function Delta({ value, suffix = "" }) {
  if (value == null) return null;
  if (value === 0) return <span className="delta flat">— 0{suffix}</span>;
  return (
    <span className={`delta ${value > 0 ? "up" : "down"}`}>
      <Icon name={value > 0 ? "arrow-up-short" : "arrow-down-short"} />
      {number(Math.abs(value))}
      {suffix}
    </span>
  );
}
export function OnlineValue({row,detail=false}) {
  const {state,value,at}=onlineReading(row);
  const stale=state==='stale';
  const status=stale?'待更新':state==='unknown'?'尚无有效数据':'';
  const description=[status,at?'最后有效更新 '+clock(at):''].filter(Boolean).join(' · ');
  return <div className={'metric-value online-reading'+(stale?' stale':'')} data-online-state={state} title={description}>
    <strong className={detail?'insight-online-value':undefined}>
      {value===null?'—':detail?number(value):compact(value)+'人'}
    </strong>
    {detail?<small className="insight-timestamp">{description||(!row.enabled?'监控已暂停':'未开播')}</small>:
      status?<small className="online-status">{stale?'待更新 · '+clock(at):'未取得'}</small>:null}
    {!detail&&state==='fresh'&&<Delta value={row.online_delta}/>}
  </div>;
}
export function LastRankSample({value, at, now, unit='', label, description}) {
  const seconds=at!=null&&Number.isFinite(now)?Math.max(0,Math.floor(now-at)):null;
  const age=seconds==null?'':seconds<60?`${seconds} 秒`:`${Math.floor(seconds/60)} 分钟`;
  return <><strong title={description??(value==null?undefined:`${number(value)}${unit}`)}>{label??(value==null?'—':`${compact(value)}${unit}`)}</strong>
    <small className="data-delay">待更新{at?` · ${clock(at)}`:''}{age?` · 停更 ${age}`:''}</small></>;
}
export function ApproximateRank({text,at,stale,now,metric}) {
  const quantity=metric==='supporters'?text.replace(/人助力$/, '人'):text.replace(/^当前|人气值$/g,'');
  const minimum=quantity.includes('+');
  const label=minimum?quantity:`约 ${quantity}`;
  const description=minimum?'平台仅提供下限':'平台仅提供约数';
  return stale?<LastRankSample label={label} description={description} at={at} now={now}/>:<>
    <strong title={description}>{label}</strong>
    <small>{minimum?'平台下限':'平台约数'} · {clock(at)}</small>
  </>;
}
export function RankReading({reading,children}) {
  return <span className={'rank-reading'+(reading.stale?' is-stale':'')} title={reading.title}
    data-rank-state={reading.kind} data-rank-stale={reading.stale}>
    {children??reading.label}{reading.stale&&<small className="rank-stale-tag">停更</small>}
  </span>;
}
function SupporterReading({ row, scope, epoch, active=true }) {
  const reading=rankReading(row,'supporters');
  return <RankReading reading={reading}>
    <GrowthValue value={reading.value} scope={scope} epoch={epoch} at={reading.at}
      active={active&&!reading.stale}>{reading.label}</GrowthValue>
  </RankReading>;
}
export function BoardSupporters({ row, epoch, hour }) {
  return <SupporterReading row={row} epoch={epoch}
    scope={`board:popularity:${row.anchor_id}:${row.room_id}:${hour}:${row.supporters_source}:${row.supporters_provider}:supporters`}/>;
}
export function BoardSupporterGap({ row }) {
  const gap = row.next_gap?.supporters;
  const eligible = row.rank >= 1 && row.rank <= 10;
  const reason = !eligible ? '仅计算榜单前十名与下一名的差值'
    : gap != null ? '当前名次的精确助力人数减去下一名，单位：人'
    : !row.next_gap ? '暂无下一名的可比较数据'
    : row.supporters == null ? '当前主播的精确助力人数未提供，无法计算差值'
    : '下一名的精确助力人数未提供，无法计算差值';
  return <td className="gap-cell" title={reason} aria-label={`助力人数差值：${eligible ? gapNumber(gap) : '—'}。${reason}`}>
    {eligible ? gapNumber(gap) : '—'}
  </td>;
}
export function MonitorPopularity({row,epoch}) {
  const reading=rankReading(row,'popularity','popularity',{exactOnly:true});
  const active=Boolean(row.enabled)&&reading.value!==null&&!reading.stale&&!metricStale(row,'popularity');
  const scope=`monitor:${row.id}:${row.room_id}:${row.hour_start}:${row.popularity_source}:${row.popularity_provider}:popularity`;
  return <div className="metric-value">
    <strong><RankReading reading={reading}>
      <GrowthValue value={reading.value} scope={scope} epoch={epoch} at={reading.at} active={active}>{reading.label}</GrowthValue>
    </RankReading></strong>
    {active&&<Delta value={row.popularity_delta}/>}
  </div>;
}
export function MetricValue({ row, metric, epoch=null, compactSupporters=false }) {
  if(metric==='online')return <OnlineValue row={row}/>;
  if(metric==='supporters'&&compactSupporters)return <SupporterReading row={row} epoch={epoch}
    active={row.enabled&&!metricStale(row,metric)}
    scope={`monitor:${row.id}:${row.room_id}:${row.hour_start}:${row.supporters_source}:${row.supporters_provider}:supporters`}/>;
  const approximation=row[metric+'_approx'];
  if(approximation)return <div className="metric-value"><ApproximateRank text={approximation} at={row[metric+'_approx_at']}
    stale={row[metric+'_stale']} now={Date.now()/1000} metric={metric}/></div>;
  const definition = METRICS[metric];
  const fallback =
    metric === "supporters"
      ? (row.supporters_display || "").replace("助力", "")
      : metric === "popularity"
        ? (row.popularity_display || "")
            .replace("当前", "")
            .replace("人气值", "")
        : "";
  const value = row[metric];
  const updated = metric==="supporters"?row.supporters_at:row.popularity_value_at;
  const last = row.last_sample;
  const stale = metricStale(row,metric);
  if(row.enabled&&row[metric+'_stale'])return <div className="metric-value">
    <LastRankSample value={row[metric+'_last_value']} at={updated} now={Date.now()/1000} unit={definition.unit}/></div>;
  return (
    <div
      className="metric-value"
      title={`${value != null ? `${number(value)}${definition.unit}` : fallback ? "数据源仅提供此显示值" : `${definition.label}暂缺`}${updated ? ` · 更新于 ${clock(updated)}` : last?.at ? ` · 上次采样 ${dateTime(last.at)}：${last[metric]==null?'未取得':number(last[metric])+definition.unit}` : ""}`}
    >
      <strong>
        <GrowthValue value={value} scope={`monitor:${row.id}:${row.room_id}:${row.hour_start}:${row[metric+"_source"]}:${row[metric+"_provider"]}:${metric}`} epoch={epoch} at={updated} active={row.enabled&&!stale}>
        {value == null
          ? fallback || "—"
          : `${compact(value)}${definition.unit}`}
        </GrowthValue>
      </strong>
      {!stale && <Delta value={row[definition.delta]} />}
      {last?.at && value==null && <small className="data-delay">上次采样 {clock(last.at)}</small>}
    </div>
  );
}


