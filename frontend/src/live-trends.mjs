// Observed shared state only: no timers, requests, extrapolation or database writes.
const metrics=['popularity','supporters'];
export function advanceLiveTrends(previous,rows,epoch,now=Date.now()/1000){
  const old=previous?.epoch===epoch?previous:{epoch,series:{},revision:(previous?.revision||0)+1};
  const series={};let changed=old!==previous;
  for(const row of rows.slice(0,20)){
    if(!row.enabled||!row.room_id)continue;
    const scope=`${row.room_id}:${row.hour_start}`;
    const before=old.series[row.id]?.scope===scope?old.series[row.id]:null;
    const entry={scope,id:row.id,nickname:row.nickname};
    for(const metric of metrics){
      const prior=before?.[metric]||{at:0,points:[]};
      const value=row[metric];
      const ownTime=metric==='popularity'?row.popularity_value_at:row.supporters_at;
      const legacyTime=!('popularity_value_at' in row)&&!('supporters_at' in row)?row.popularity_at:null;
      const at=value==null&&row[metric+'_approx_at']!=null?row[metric+'_approx_at']:ownTime??legacyTime;
      let points=prior.points.filter(p=>p.at>=now-600);
      if(points.length!==prior.points.length)changed=true;else points=prior.points;
      if((value==null||Number.isSafeInteger(value)&&value>=0)&&Number.isFinite(at)&&at>prior.at&&at<=now+5&&now-at<=90){
        const last=points.at(-1);
        if(!last||last[metric]!==value){
          points=[...points,{at,[metric]:value??null,hour_start:row.hour_start,room_id:row.room_id}].slice(-600);changed=true;
        }
        entry[metric]={at,points};
      }else entry[metric]={...prior,points};
    }
    series[row.id]=entry;
    if(!before||before.nickname!==row.nickname)changed=true;
  }
  if(Object.keys(old.series).some(id=>!series[id]))changed=true;
  return {epoch,series,revision:old.revision+(changed?1:0)};
}

export function mergeLiveTrends(history,live,metric,range,now=Date.now()/1000){
  if(!metrics.includes(metric))return history;
  const currentHour=range==='current_hour'?Math.floor(now/3600)*3600:null;
  // A stale snapshot from the preceding statistical hour must not mask
  // a confirmed update from the current hour, even if written later.
  const correctHour=p=>currentHour===null||p.hour_start==null||p.hour_start===currentHour;
  const known=new Map((history.series||[]).map(s=>[s.id,{...s,points:s.points.filter(correctHour)}]));
  let to=history.to||now;
  for(const entry of Object.values(live?.series||{})){
    const base=known.get(entry.id)||{id:entry.id,nickname:entry.nickname,points:[]};
    const last=base.points.reduce((t,p)=>Math.max(t,p.at),0);
    const extra=entry[metric].points.filter(p=>p.at>last&&p.at<=now&&correctHour(p));
    if(extra.length) {
      known.set(entry.id,{...base,points:[...base.points,...extra]});
      to=Math.max(to,extra.at(-1).at);
    }
  }
  const span=range==='15m'?900:range==='30m'?1800:(Number(range)||1)*3600;
  const from=currentHour??to-span;
  return {...history,from,to,series:[...known.values()].map(s=>({...s,points:s.points.filter(p=>p.at>=from&&p.at<=to)}))};
}
