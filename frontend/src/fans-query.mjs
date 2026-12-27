export function selectableAnchors(rows) {
  const seen=new Set();
  return rows.filter(r=>/^[1-9]\d{4,23}$/.test(String(r.anchor_id||''))&&!seen.has(String(r.anchor_id))&&seen.add(String(r.anchor_id)));
}
export function queryError(value) {
  const d=value?.detail;
  return typeof d==='string'?d:typeof d?.message==='string'?d.message:'查询未完成，请稍后重试';
}
export function badgeLabel(row) {
  return row.state==='found'&&Number.isInteger(row.level)&&row.level>0?`Lv.${row.level}`:'未确认';
}
export function partitionFansResults(rows) {
  const confirmed=[],unknown=[];
  rows.forEach((row,index)=>{
    if(row.state==='found'&&Number.isInteger(row.level)&&row.level>0)confirmed.push({row,index});
    else unknown.push(row);
  });
  confirmed.sort((a,b)=>b.row.level-a.row.level||a.index-b.index);
  return {found:confirmed.map(item=>item.row),unknown};
}
export function entitlementState(value){return value===true?'on':value===false?'off':'unknown';}
export function badgeImageUrl(row){
  return checkedBadgeImage(row,row.lamp_icon_url||row.badge_icon_url);
}
function checkedBadgeImage(row,url){
  if(row.state!=='found'||!Number.isInteger(row.level)||row.level<=0||typeof url!=='string')return '';
  try{
    const u=new URL(url);
    const m=u.pathname.match(/^\/img\/webcast\/(?:fansclub_level_v6_(?:lightdown_)?|star_guard_advanced_(?:gray_)?badge_|ranklist_fansclub_pop_super_badge_)([1-9]\d{0,2})(?:_xmp)?\.png(?:~tplv-obj\.image)?$/);
    return u.protocol==='https:'&&u.hostname.endsWith('.douyinpic.com')&&!u.username&&!u.password&&!u.port&&!u.search&&!u.hash&&m&&Number(m[1])===row.level?u.href:'';
  }catch{return '';}
}
export function guardMedalImageUrl(row){
  const guard=starGuardPresentation(row);
  if(guard.state==='unknown'||row.state!=='found'||!Number.isInteger(row.level)||row.level<=0||row.level>999)return '';
  if(guard.state==='on'||guard.variant==='dim'){
    const current=checkedBadgeImage(row,row.badge_icon_url);
    const stem=guard.variant==='dim'?'star_guard_advanced_gray_badge_':'star_guard_advanced_badge_';
    return current&&new URL(current).pathname.includes('/'+stem)?current:'';
  }
  // An unlit illustration, never a claim that this asset was returned as the
  // user's active badge. Grade reuses the lamp grade at the user's request.
  return `https://p3-webcast.douyinpic.com/img/webcast/star_guard_advanced_badge_${row.level}_xmp.png~tplv-obj.image`;
}
export function starGuardPresentation(row){
  const value=row.star_guard_badge;
  const verified=row.star_guard_badge_source==='matching_profile_badges'&&
    ((value===true&&row.star_guard_badge_reason==='matching_guard_badges')||
     (value===false&&['matching_plain_badges','matching_dim_guard_badges'].includes(row.star_guard_badge_reason)));
  const state=verified?entitlementState(value):'unknown';
  const dim=verified&&row.star_guard_badge_reason==='matching_dim_guard_badges';
  const description=state==='on'?'未到期':dim?'已到期':state==='off'?'未开通':'星守护未确认';
  const detail=state==='on'?'按两处一致的亮色星守护徽章推定，未取得付费有效期':
    dim?'按两处一致的灰色星守护徽章推定已到期，未取得付费有效期':
    state==='off'?'按两处一致的普通灯牌徽章推定，包含长期到期而不再显示星守护标识的情况，不代表历史上从未开过':
    '资料缺失、徽章样式未支持或上下文冲突，不能据此判定开通或未开通';
  return {value:verified?value:null,state,description,detail,variant:dim?'dim':''};
}

export function planFansBatches(ids,anchorText='') {
  const remaining=[...new Set(ids)],batches=[];
  if(anchorText.trim())batches.push({anchor_ids:remaining.splice(0,4),anchor_text:anchorText.trim()});
  while(remaining.length)batches.push({anchor_ids:remaining.splice(0,5),anchor_text:''});
  return batches;
}
export function planReferenceBatches(ids) {
  return planFansBatches(ids).map(b=>({reference_ids:b.anchor_ids}));
}
export function pauseFansQuery(ms,signal) {
  return new Promise((resolve,reject)=>{
    const abort=()=>{clearTimeout(timer);signal?.removeEventListener('abort',abort);reject(new DOMException('查询已取消','AbortError'));};
    const timer=setTimeout(()=>{signal?.removeEventListener('abort',abort);resolve();},ms);
    if(signal?.aborted)abort();else signal?.addEventListener('abort',abort,{once:true});
  });
}
export async function runFansBatches({target,batches,request,signal,cancelContext=async()=>{},onBatch=()=>{},onProgress=()=>{},now=()=>performance.now(),wait=pauseFansQuery}) {
  let last=-Infinity,expected=null,processed=0,queryToken=null;
  const count=b=>(b.reference_ids||b.anchor_ids||[]).length+Boolean(b.anchor_text);
  const total=batches.reduce((n,b)=>n+count(b),0);
  try{for(const [index,batch] of batches.entries()){
    if(signal.aborted)throw new DOMException('查询已取消','AbortError');
    const delay=Math.max(0,10500-(now()-last));
    if(delay){onProgress({state:'waiting',processed,total});await wait(delay,signal);}
    if(signal.aborted)throw new DOMException('查询已取消','AbortError');
    onProgress({state:'querying',processed,total});last=now();
    if(index===0)queryToken=Array.from(crypto.getRandomValues(new Uint8Array(24)),n=>n.toString(16).padStart(2,'0')).join('');
    const result=await request({target,...batch,keep_context:index<batches.length-1,...(queryToken?{query_token:queryToken}:{}),...(index===0?{start_context:true}:{})},signal);
    if(signal.aborted)throw new DOMException('查询已取消','AbortError');
    if(!result?.person?.uid||!Array.isArray(result.results))throw Error('平台返回的查询资料不完整，已停止');
    if(expected&&(result.person.uid!==expected.uid||(expected.sec_uid&&result.person.sec_uid!==expected.sec_uid)))throw Error('查询对象身份发生变化，已停止后续查询');
    expected=expected||result.person;
    queryToken=result.query_token||null;
    target=expected.sec_uid?'https://www.douyin.com/user/'+expected.sec_uid:'https://www.iesdouyin.com/share/user/'+expected.uid;
    processed+=result.stopped?result.results.length:count(batch);
    onBatch(result);onProgress({state:result.stopped?'stopped':processed===total?'completed':'querying',processed,total});
    if(result.stopped)throw Error(result.stopped.message||'平台未能继续查询，已停止');
  }}finally{if(queryToken)await cancelContext(queryToken).catch(()=>{});}
}
