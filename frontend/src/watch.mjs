import {rowRanks} from './workbench.mjs';
import {monitoredPKScore,scoreInteger} from './pk-format.mjs';
import {onlineReading} from './monitoring.mjs';

export function watchEngine(){
  const memory=new Map(),last=new Map();
  let epoch,stamp,previous;
  return (rows,ranks,now,connection,rules)=>{
    const events=[];
    if(connection!==epoch||stamp>now||now-stamp>30||previous!==rules)memory.clear();
    epoch=connection;stamp=now;previous=rules;
    if(!rules?.enabled||!now)return events;
    const active=new Set();
    for(const r of rows){
      if(!r.enabled)continue;
      active.add(r.id);
      const old=memory.get(r.id);
      const state=r.stream_status,pk=r.pk?.current,round=pk?.battle_id;
      const current={state,round,phase:pk?.state,room:r.room_id,signals:r.watch_signals};
      memory.set(r.id,current);
      function push(kind,label){
        if(!old)return;
        const id=r.id+'|'+kind;
        if(now-(last.get(id)??-Infinity)<rules.cooldown)return;
        last.set(id,now);
        events.push({at:now,name:r.nickname,label,id:r.id,kind});
      }
      if(rules.live&&old?.state==='offline'&&state==='live')push('start','开播');
      if(rules.live&&old?.state==='live'&&state==='offline')push('stop','下播');
      if(rules.pk&&round&&old?.round===round&&old.phase==='active'&&pk.state==='finished')push('finish','PK 结束');
      if(state!=='live'||!r.room_id)continue;
      const same=old?.state==='live'&&old.room===r.room_id;
      const reading=onlineReading(r,now);
      current.online=reading.state==='fresh'?reading.value:null;
      current.swing=current.online!=null?r.online_changes?.[5]?.delta:null;
      current.stale=['online','popularity','supporters'].filter(k=>k==='online'?reading.state==='stale':r[k+'_stale']);
      current.rank=rowRanks(r,ranks).hour;
      current.hour=r.hour_start;
      current.score=pk?.state==='active'?scoreInteger(monitoredPKScore(pk).value):null;
      if(same){
        const newlyStale=current.stale.filter(k=>!old.stale?.includes(k));
        if(rules.stale&&newlyStale.length)push('stale',newlyStale.map(k=>({online:'在线',popularity:'人气',supporters:'助力'})[k]).join('、')+'数据停更');
        if(rules.pk&&current.phase==='active'&&old.round!==round)push('pk','PK 开始');
        if(rules.score&&current.score!=null&&current.score>=rules.score&&
          old.round===round&&old.score!=null&&old.score<rules.score)push('score','PK 积分达到 '+current.score.toLocaleString());
        if(rules.online&&current.online>=rules.online&&old.online!=null&&old.online<rules.online)push('online','在线达到 '+current.online);
        if(rules.swing&&Math.abs(current.swing)>=rules.swing&&old.swing!=null&&
          (Math.abs(old.swing)<rules.swing||old.swing*current.swing<0))push('swing','近 5 分钟在线 '+(current.swing>0?'+':'')+current.swing);
        if(rules.rank&&current.rank<=rules.rank&&current.rank>0&&old.rank>rules.rank&&current.hour===old.hour)
          push('rank','进入小时榜第 '+current.rank+' 名');
        for(const [kind,[at,value]] of Object.entries(r.watch_signals||{})){
          if(at!==old.signals?.[kind]?.[0]&&now-at<30&&now>=at)
            push(kind,kind==='gift'?'单次入账 '+value+' 钻':'关键词 60 秒内达到 '+value+' 条');
        }
      }
      for(const key of ['popularity','supporters']){
        if(!rules[key])continue;
        const value=r[key],at=r[key==='popularity'?'popularity_value_at':'supporters_at'];
        const source=r[key+'_provider']+'|'+r[key+'_source'];
        if(!Number.isSafeInteger(value)||!at||r[key+'_stale']||now-at>30||now<at||!current.hour)continue;
        const prior=same&&old.hour===current.hour?old[key]:null;
        if(prior&&at<=prior.at){current[key]=prior;continue;}
        if(!prior||prior.source!==source||at-prior.at>30||value<prior.value){
          current[key]={source,at,value,points:[[at,value]]};continue;
        }
        const points=prior.points.filter(([t])=>at-t<=60).slice(-119);
        const delta=value-(points[0]?.[1]??value);
        if(delta>=rules[key]&&!prior.above)push(key,(key==='popularity'?'人气':'助力')+' '+Math.ceil(at-points[0][0])+'秒内 +'+delta.toLocaleString());
        points.push([at,value]);current[key]={at,value,source,points,above:delta>=rules[key]};
      }
    }
    for(const id of memory.keys())if(!active.has(id))memory.delete(id);
    for(const [id,t] of last)if(now-t>3600)last.delete(id);
    return events;
  };
}
