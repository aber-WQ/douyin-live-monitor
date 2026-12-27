export function scoreInteger(value){
  return typeof value==='string'&&/^\d+$/.test(value)?BigInt(value):null;
}
export function scoreText(value){const n=scoreInteger(value);return n===null?'—':n.toLocaleString('en-US');}
export function monitoredPKScore(record) {
  const score = record?.players?.find(player => player.anchor_id === record.anchor_id)?.score;
  if (record?.score_basis === 'room_battle') {
    return { value: score?.team_value ?? null, display: score?.team_display, team: true };
  }
  return { value: record?.own_score ?? null, display: score?.display, team: false };
}
function decimal(n,base){const v=(n*100n+base/2n)/base;return `${v/100n}.${String(v%100n).padStart(2,'0')}`;}
export function scoreCompact(value){
  const n=scoreInteger(value);if(n===null)return '—';
  return n>=100000000n?`${decimal(n,100000000n)}亿`:n>=10000n?`${decimal(n,10000n)}万`:n.toLocaleString('en-US');
}
export function scoreRatio(left,right){
  const a=scoreInteger(left),b=scoreInteger(right);if(a===null||b===null)return null;
  return {percent:a+b===0n?null:Number(a*10000n/(a+b))/100,gap:scoreText(String(a>b?a-b:b-a)),leader:a===b?'tie':a>b?'left':'right'};
}
export function remainingSeconds(record,now=Date.now()/1000){
  if(record?.state!=='active'||!Number.isFinite(record.scheduled_end)||!Number.isFinite(record.platform_clock_at)||!Number.isFinite(record.observed_clock_at))return null;
  return Math.max(0,Math.ceil(record.scheduled_end-record.platform_clock_at-Math.max(0,now-record.observed_clock_at)));
}
function isTeamRound(record,players){
  return record.team_mode===1||players.some(p=>p.team_id)||(record.team_mode==null&&players.some(p=>p.score?.team_rank));
}
export function nativePlacement(player){
  const rank=player?.score?.rank;
  return !player?.result_conflict&&Number.isSafeInteger(rank)&&rank>0?rank:null;
}
function teamScore(members,finished){
  const readings=members.map(p=>p.score).filter(Boolean);
  // A live team total is repeated on members. Compare values from the latest
  // team observation, since a packet may update only a subset of the players.
  const latest=finished?null:Math.max(-Infinity,...readings.map(s=>s.team_observed_at??-Infinity));
  const current=Number.isFinite(latest)?readings.filter(s=>s.team_observed_at===latest):readings;
  const values=new Set(current.map(s=>s.team_value).filter(value=>scoreInteger(value)!==null));
  const displays=new Set(current.map(s=>s.team_display).filter(Boolean));
  return {score:values.size===1?[...values][0]:null,display:displays.size===1?[...displays][0]:null};
}
export function pkSides(record){
  if(!record?.players?.length)return [];
  const players=[...record.players],own=players.find(p=>p.anchor_id===record.anchor_id);
  if(!isTeamRound(record,players)){
    const ranking=players.length>2;
    players.sort((a,b)=>ranking?(nativePlacement(a)??Infinity)-(nativePlacement(b)??Infinity):a===own?-1:b===own?1:0);
    return players.map(p=>({key:p.anchor_id,players:[p],score:p.score?.value??null,display:p.score?.display,
      rank:nativePlacement(p),ranking,own:p===own,color:p===own?'blue':ranking?'neutral':'red'}));
  }
  const teams=new Map(),pending=[];
  for(const p of players){
    if(!p.team_id||p.team_conflict){pending.push(p);continue;}
    if(!teams.has(p.team_id))teams.set(p.team_id,[]);teams.get(p.team_id).push(p);
  }
  const ownTeam=own&&!own.team_conflict?own.team_id:null;
  const sides=[...teams].sort(([a],[b])=>a===ownTeam?-1:b===ownTeam?1:a.localeCompare(b)).map(([key,members])=>({
    key:`team:${key}`,players:members,...teamScore(members,record.state==='finished'),team:true,own:key===ownTeam,
    color:key===ownTeam?'blue':ownTeam&&teams.size===2?'red':'neutral'
  }));
  if(pending.length)sides.push({key:'unassigned',players:pending,pending:true,color:'neutral',score:null});
  return sides;
}
export const confirmedResultLabels={win:'胜',loss:'负',draw:'平'};
export function pkOutcome(record){
  if(confirmedResultLabels[record.result])return {label:confirmedResultLabels[record.result],tone:record.result};
  if(record.state==='interrupted'||record.finish_observed===false)return {label:'未收到结算',tone:'unknown'};
  const players=record.players||[];
  const rank=nativePlacement(players.find(p=>p.anchor_id===record.anchor_id));
  if(players.length>2&&!isTeamRound(record,players)&&rank!=null){
    return {label:`第${rank}名`,tone:'placement',title:'已确认个人名次，胜负待确认'};
  }
  return {label:'胜负待确认',tone:'unknown',title:'已收到结算，胜负证据不足或存在冲突'};
}
export function pkPhase(record){return !record?'未观测到PK':record.state==='finished'?'已结束':record.state==='interrupted'?'观测中断':record.score_basis==='room_battle'?'跨房PK进行中':'PK进行中';}
export function scoreCoverage(summary){
  const total=summary?.finished_rounds,exact=summary?.confirmed_scored_rounds;
  return Number.isSafeInteger(total)&&Number.isSafeInteger(exact)&&total>0&&exact>=0&&exact<=total?`精确结算积分 ${exact}/${total} 场`:null;
}
