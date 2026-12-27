export function trendPoints(points, metric, bucket = 30) {
  const result = [];
  let previous;
  for (const point of points) {
    const boundary = previous && (point.breakBefore || point.room_id !== previous.room_id ||
      point.at - previous.at > Math.max(90, bucket * 2.5));
    if (boundary) result.push([(previous.at + point.at) * 500, null]);
    result.push([point.at * 1000, point[metric] ?? null]);
    previous = point;
  }
  return result;
}

export function trendRequest(range) {
  if (['current_hour','15m','30m'].includes(range)) return {window:range,hours:1};
  return {window:'rolling',hours:[1,6,24,168].includes(Number(range))?Number(range):1};
}

export function trendQueries(ranges) {
  const groups=new Map();
  for(const metric of ['popularity','supporters','online']){
    const range=ranges[metric]||(metric==='online'?'15m':'current_hour');
    const request=trendRequest(range);
    const key=`${request.window}:${request.hours}`;
    if(!groups.has(key))groups.set(key,{key,range,metrics:[]});
    groups.get(key).metrics.push(metric);
  }
  return [...groups.values()];
}

export function trendView(data, metric, range, now=Date.now()/1000) {
  if(range==='rank_hour'){
    const hour=data.from;
    return {series:data.series||[],from:hour,to:hour+3599.999,hour_start:hour};
  }
  const current=range==='current_hour';
  const hour=Math.floor(now/3600)*3600;
  const series=(data.series||[]).map(s=>({...s,points:s.points.filter(p=>!current||p.at>=hour&&p.at<=now).map(p=>
    current && p.hour_start!==hour ? {...p,popularity:null,supporters:null} : p)}));
  if(current&&metric!=='online')return {series,from:hour,to:hour+3599.999,hour_start:hour};
  const times=series.flatMap(s=>s.points.filter(p=>p[metric]!=null).map(p=>p.at));
  const end=current?now:data.to||now;
  const lower=current?hour:data.from||end-3600;
  const first=times.length?Math.min(...times):end-60;
  const start=Math.max(lower,Math.min(first,end-60));
  return {series,from:start,to:Math.max(end,start+1),hour_start:hour};
}

export function nearestTrendPoint(points, timestamp) {
  if (!Number.isFinite(timestamp)) return null;
  let low = 0, high = points.length;
  while (low < high) {
    const mid = (low + high) >>> 1;
    if (points[mid].at < timestamp) low = mid + 1;
    else high = mid;
  }
  const earlier = points[low - 1], later = points[low];
  if (!earlier) return later ?? null;
  return !later || timestamp - earlier.at <= later.at - timestamp ? earlier : later;
}

// Each streamer samples at its own time: do not rely on ECharts returning
// every series at precisely the same x coordinate, or invent interpolation.
export function trendTooltipRows(series, metric, timestamp, bucket = 30, tolerance = Math.max(90,bucket*2.5)) {
  return series.map(s => {
    const nearest = nearestTrendPoint(s.points, timestamp);
    const valid = nearest && Math.abs(nearest.at-timestamp) <= tolerance;
    if (valid && nearest.approximateLabel) return {id:s.id,name:s.nickname,value:null,at:nearest.at,
      approximateLabel:nearest.approximateLabel};
    return {id:s.id,name:s.nickname,value:valid ? nearest[metric] ?? null : null,at:valid ? nearest.at : null};
  });
}

export const gapNumber = value => value == null ? '—' : Number(value).toLocaleString('zh-CN');

export function applyStatePatch(previous, frame) {
  if(frame.type !== 'state_patch') return frame;
  if(!previous || frame.seq !== previous.seq + 1) throw new Error('需要重新同步页面数据');
  if(!frame.removed.length&&!frame.streamers.length&&!frame.order)
    return {...previous,...frame.meta,seq:frame.seq};
  const rows=new Map(previous.streamers.map(row=>[row.id,row]));
  for(const id of frame.removed) rows.delete(id);
  for(const change of frame.streamers){
    const row={...rows.get(change.id),...change};
    delete row.__unset;
    for(const key of change.__unset||[]) delete row[key];
    rows.set(change.id,row);
  }
  const order=frame.order||[...rows.keys()];
  return {...previous,...frame.meta,seq:frame.seq,streamers:order.map(id=>rows.get(id)).filter(Boolean)};
}

export function moveItem(ids, source, target) {
  if (source === target || !ids.includes(source) || !ids.includes(target)) return ids;
  const next = ids.filter(id => id !== source);
  next.splice(ids.indexOf(target), 0, source);
  return next;
}

export function signedGap(value, unit = '') {
  return value == null ? '无法精确比较' : `${value > 0 ? '+' : value < 0 ? '−' : ''}${Math.abs(value).toLocaleString('zh-CN')}${unit}`;
}

export function giftFlowNotice(row, now = Date.now() / 1000) {
  const d = row.diagnostics;
  if (!row.enabled || (row.gift_status ? row.gift_status!=='collecting' : row.status!=='live') || !d) return '';
  const quiet = now - (d.last_gift_message_at || d.connected_at || d.since);
  if (d.last_packet_at && now - d.last_packet_at <= 60 && quiet >= (d.last_gift_message_at ? 120 : 60)) {
    return `消息仍在接收，${Math.floor(quiet / 60)} 分钟未见标准礼物；可能暂无送礼，也可能礼物下发中断`;
  }
  return '';
}

export const canReconnectGifts = (row,now=Date.now()/1000) => row.transport==='message_ws' && Boolean(giftFlowNotice(row,now));

export function giftRecoveryNotice(row,now=Date.now()/1000){
  if(row.transport!=='message_ws'||!giftFlowNotice(row,now))return '';
  const r=row.gift_recovery;
  if(!r)return '自动恢复状态未提供';
  const seconds=Math.max(0,Math.ceil((r.next_automatic_at||now)-now));
  if(r.state==='observing')return `自动恢复观察中，约 ${seconds} 秒后再评估`;
  if(r.state==='cooldown')return `自动恢复冷却中，约 ${seconds} 秒后再评估`;
  if(r.state==='attempt_limit')return `本轮自动恢复已达 ${r.maximum_attempts} 次，约 ${seconds} 秒后再评估`;
  if(r.state==='due')return '已满足静默恢复条件，等待采样任务执行';
  if(r.state==='reconnecting')return '已请求恢复，等待新连接';
  if(r.state==='waiting_first_gift')return '尚无初始礼物，不因静默自动重连';
  return '';
}

export function metricStale(row,metric,now=Date.now()/1000){
  const at=metric==='online'?row.online_at:metric==='supporters'?row.supporters_at:row.popularity_value_at;
  return Boolean(row.enabled&&at&&now-at>(metric==='online'?60:90));
}

export function onlineReading(row,now=Date.now()/1000){
  const at=Number.isFinite(row.online_at)&&row.online_at>0?row.online_at:null;
  const value=Number.isInteger(row.online)&&row.online>=0?row.online:null;
  if(!row.enabled||row.stream_status==='offline')return {state:'inactive',value:null,at};
  if(!at)return {state:'unknown',value:null,at:null};
  if(row.stream_status!=='live'||row.online_stale||metricStale(row,'online',now)||value===null)
    return {state:'stale',value,at};
  return {state:'fresh',value,at};
}
