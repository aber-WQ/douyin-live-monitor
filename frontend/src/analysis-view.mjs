import {dateTime,number} from './formatting.mjs';
import {accent,positive} from './chart-palette.mjs';

export const INTERACTIONS={
  chat_count:'已观测弹幕',entry_count:'已观测进场',like_delta:'已观测点赞增量',
  follow_events:'已观测关注',share_events:'已观测分享',club_joins:'粉丝团加入',club_upgrades:'粉丝团升级',
};
export const ANALYSIS_TABS={flow:'直播流量',activity:'互动',gifts:'礼物与人气票',pk:'PK 阶段'};
export const GIFT_METRICS={gift_quantity:'已采集礼物',known_diamonds:'已知钻石',located_tickets:'可定位人气票',
  compare:'人气票送礼人 / 平台助力'};
export const PHASES={before:'PK 前',during:'PK 中',after:'PK 后'};
export const signed=value=>value==null?'—':(value>0?'+':'')+number(value);
export const percent=value=>Number.isFinite(value)?value.toLocaleString('zh-CN',{maximumFractionDigits:1})+'%':'—';
export const decimal=value=>value==null?'—':value.toLocaleString('zh-CN',{maximumFractionDigits:1});
export const duration=value=>value==null?'—':value<60?`${Math.round(value)} 秒`:
  value<3600?`${Math.floor(value/60)} 分 ${Math.round(value%60)} 秒`:`${Math.floor(value/3600)} 小时 ${Math.floor(value%3600/60)} 分`;
export const localField=seconds=>seconds?new Date(seconds*1000+28800000).toISOString().slice(0,19):'';
export const parseLocal=value=>value?Date.parse(value+'+08:00')/1000:null;
export const spanText=(start,end)=>start==null||end==null?'—':dateTime(start)+' – '+dateTime(end);

export function analyzeSeries(data,tab,metric){
  const online=[];
  let previous=null;
  for(const p of data.online){
    if(previous&&p.break)online.push([(previous.at+p.at)*500,null]);
    online.push([p.at*1000,p.online,p.grain]);
    previous=p;
  }
  const bars=(key,name,color='#4769c6')=>({name,type:'bar',data:data.intervals.filter(row=>row.complete)
    .map(row=>[(row.minute+row.interval_seconds/2)*1000,row[key]??null,row.interval_seconds,row.minute]),color});
  const ranking=key=>{
    const points=[];
    let old=null;
    for(const row of data.intervals){
      const at=row[key+'_at'],value=row[key];
      if(at==null||value==null||at<data.from||at>=data.to){old=null;continue;}
      if(!old&&points.length)points.push([at*1000-1,null]);
      if(old&&(Math.floor(at/3600)!==Math.floor(old.at/3600)||row.minute!==old.minute+old.grain))points.push([(at+old.at)*500,null]);
      points.push([at*1000,value,row.interval_seconds]);
      old={at,minute:row.minute,grain:row.interval_seconds};
    }
    return {name:key==='supporters'?'平台助力人数':'本小时人气值',type:'line',data:points,color:accent};
  };
  let extra;
  if(tab==='activity')extra=[bars(metric,INTERACTIONS[metric])];
  else if(tab==='gifts'&&metric==='located_tickets')extra=[{name:GIFT_METRICS[metric],type:'bar',color:accent,
    data:(data.tickets.points||[]).filter(row=>row.located_tickets!=null)
      .map(row=>[(row.at+30)*1000,row.located_tickets,60,row.at])}];
  else if(tab==='gifts'&&metric==='compare'){
    const people=[];
    let previous=null;
    for(const p of data.tickets.points||[]){
      if(previous!==null&&p.at-previous>60)people.push([(previous+p.at)*500+60000,null]);
      people.push([Math.min(p.at+60,data.to)*1000,p.cumulative_senders,60,p.at]);
      previous=p.at;
    }
    extra=[{name:'本地已识别人气票送礼人（区间累计）',type:'line',showSymbol:true,color:positive,data:people},ranking('supporters')];
  }
  else if(tab==='gifts')extra=[bars(metric,GIFT_METRICS[metric],accent)];
  else if(tab==='pk')extra=[ranking(metric)];
  else extra=[bars('online_net','在线末值净变化',positive)];
  return {online,extra};
}

// Integral of observed concurrency. Never project across the missing part of a session.
export function observationTime({online_seconds:seconds, online_average:mean, duration}){
  if(!Number.isFinite(seconds)||seconds<=0||!Number.isFinite(mean)||mean<0||
     !Number.isFinite(duration)||duration<=0||seconds>duration+1e-6)return null;
  return {personMinutes:mean*seconds/60,coverage:Math.min(1,seconds/duration)*100};
}
