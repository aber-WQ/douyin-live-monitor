import {dateTime,number} from './formatting.mjs';

export function rankReading(row,metric,key=metric,{exactOnly=false}={}){
  const platformApproximation=row?.[key+'_approx'];
  const approximate=exactOnly?null:platformApproximation;
  const stamp=key==='popularity'?'popularity_value_at':key+'_at';
  const value=approximate||(row?.[key]??row?.[key+'_last']??row?.[key+'_last_value']);
  return reading(metric,{
    value:exactOnly&&(!Number.isSafeInteger(value)||value<0)?null:value,
    at:approximate?row?.[key+'_approx_at']:row?.[stamp],
    raw:row?.[key+'_display']||platformApproximation,
    stale:Boolean(row?.[key+'_stale']||(!approximate&&row?.[key]==null))
  });
}

export function storedRankReading(sample,metric,stale=true){
  return reading(metric,{at:sample?.[0],value:sample?.[1],raw:sample?.[2],stale});
}

function reading(metric,{value,at,raw,stale}){
  const exact=Number.isSafeInteger(value)&&value>=0;
  const approximate=typeof value==='string'&&value.length>0;
  const kind=exact?'exact':approximate?(value.includes('+')?'lower_bound':'approximate'):'unknown';
  const unit=metric==='supporters'?' 人':'';
  const label=exact?number(value)+unit:approximate?value.replace(/^(当前|约\s*)|助力$|人气值$/g,''):'—';
  const state=kind==='unknown'?'未知':kind==='lower_bound'?'平台下限':kind==='approximate'?'平台约数':'精确值';
  const isStale=stale&&kind!=='unknown';
  const title=[state+(kind==='unknown'?'':' '+label),isStale?'停更':'',raw||approximate?'原始文案 '+(raw||value):'',
    at?'最后有效更新时间 '+dateTime(at):''].filter(Boolean).join(' · ');
  return {kind,label,title,at,value:exact?value:null,stale:isStale};
}
