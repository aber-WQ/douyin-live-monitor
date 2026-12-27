import test from 'node:test';
import assert from 'node:assert/strict';
import {selectableAnchors,queryError,badgeLabel,badgeImageUrl,guardMedalImageUrl,planFansBatches,planReferenceBatches,runFansBatches,pauseFansQuery,entitlementState,starGuardPresentation,partitionFansResults} from '../src/fans-query.mjs';

test('confirmed badges sort numerically left to right with stable ties and distinct unknowns',()=>{
  const rows=[{anchor_id:'a',state:'found',level:16},{anchor_id:'b',state:'found',level:2},
    {anchor_id:'c',state:'found',level:23},{anchor_id:'d',state:'found',level:16},
    {anchor_id:'e',state:'unknown',level:90},{anchor_id:'f',state:'found',level:0},{anchor_id:'g',state:'found',level:'99'}];
  const result=partitionFansResults(rows);
  assert.deepEqual(result.found.map(row=>row.anchor_id),['c','a','d','b']);
  assert.deepEqual(result.unknown.map(row=>row.anchor_id),['e','f','g']);
  assert.equal(rows[0].anchor_id,'a');
});

test('continued batches send one opaque context and close after the last batch',async()=>{
  const calls=[],cancelled=[];const token='a'.repeat(48);
  await runFansBatches({target:'x',batches:planReferenceBatches(['1','2','3','4','5','6']),signal:new AbortController().signal,
    wait:async()=>{},cancelContext:async value=>cancelled.push(value),
    request:async body=>{calls.push(body);return {...response('123450'),...(calls.length===1?{query_token:token}:{})};}});
  assert.equal(calls[0].keep_context,true);assert.equal(calls[1].keep_context,false);
  assert.equal(calls[0].start_context,true);assert.match(calls[0].query_token,/^[0-9a-f]{48}$/);
  assert.equal(calls[1].query_token,token);assert.deepEqual(cancelled,[]);
});

test('closing during the first response cancels its known server token',async()=>{
  const controller=new AbortController(),cancelled=[];let initial;
  await assert.rejects(runFansBatches({target:'x',batches:planReferenceBatches(['1','2','3','4','5','6']),signal:controller.signal,
    request:async body=>{initial=body;controller.abort();throw new DOMException('cancelled','AbortError');},
    cancelContext:async token=>cancelled.push(token)}),{name:'AbortError'});
  assert.equal(initial.start_context,true);assert.match(initial.query_token,/^[0-9a-f]{48}$/);
  assert.deepEqual(cancelled,[initial.query_token]);
});

test('restricted current batch publishes safe partial cards before stopping all later batches',async()=>{
  let calls=0;const accepted=[],progress=[];
  await assert.rejects(runFansBatches({target:'x',batches:planReferenceBatches(['1','2','3','4','5','6']),signal:new AbortController().signal,
    request:async()=>{calls++;return {...response('123450'),results:[{anchor_id:'1',state:'found',level:16}],stopped:{code:'platform_restricted',message:'平台限制'}};},
    onBatch:value=>accepted.push(value),onProgress:value=>progress.push(value)}),/平台限制/);
  assert.equal(calls,1);assert.equal(accepted[0].results[0].level,16);
  assert.deepEqual(progress.at(-1),{state:'stopped',processed:1,total:6});
});

test('cancelling the wait releases the server context without requesting another batch',async()=>{
  const controller=new AbortController(),cancelled=[];let calls=0;
  await assert.rejects(runFansBatches({target:'x',batches:planReferenceBatches(['1','2','3','4','5','6']),signal:controller.signal,
    request:async()=>{calls++;return {...response('123450'),query_token:'b'.repeat(48)};},
    wait:async()=>controller.abort(),cancelContext:async token=>cancelled.push(token)}),{name:'AbortError'});
  assert.equal(calls,1);assert.deepEqual(cancelled,['b'.repeat(48)]);
});
test('independent query references batch without any monitoring entry id',async()=>{
  const ids=Array.from({length:13},(_,i)=>String(600000+i)),batches=planReferenceBatches(ids),calls=[];
  assert.deepEqual(batches.flatMap(b=>b.reference_ids),ids);assert.ok(batches.every(b=>!('anchor_ids' in b)&&b.reference_ids.length<=5));
  let progress;await runFansBatches({target:'x',batches,signal:new AbortController().signal,wait:async()=>{},
    request:async b=>{calls.push(b);return response('123450');},onProgress:p=>progress=p});
  assert.equal(calls.length,3);assert.equal(progress.processed,13);
});
test('only known unique anchor identities are offered',()=>{
  assert.deepEqual(selectableAnchors([{id:'a',anchor_id:'123450'},{id:'b',anchor_id:'0'},{id:'c',anchor_id:'123450'},{id:'d'}]).map(x=>x.id),['a']);
});
test('unknown and zero level are never displayed as a badge',()=>{
  for(const row of [{state:'unknown',level:16},{state:'found',level:0},{state:'found',level:'16'}])assert.equal(badgeLabel(row),'未确认');
  assert.equal(badgeLabel({state:'found',level:16}),'Lv.16');
});
test('structured API failures give a readable explanation',()=>{
  assert.equal(queryError({detail:{message:'请先选择主播'}}),'请先选择主播');
  assert.equal(queryError({detail:'请刷新页面'}),'请刷新页面');
  assert.equal(typeof queryError({}),'string');
});
test('selection above ten has no arbitrary total cap and keeps extra reference in one batch',()=>{
  const ids=Array.from({length:23},(_,i)=>'id'+i),b=planFansBatches(ids,'extra');
  assert.equal(b.flatMap(x=>x.anchor_ids).length,23);
  assert.equal(b.reduce((n,x)=>n+Boolean(x.anchor_text),0),1);
  assert.ok(b.every(x=>x.anchor_ids.length+Boolean(x.anchor_text)<=5));
  assert.equal(planFansBatches(Array.from({length:500},(_,i)=>''+i)).length,100);
});
const response=uid=>({person:{uid,sec_uid:'MS4wLjABabcdefghijk'},results:[],request_count:3});
test('queue processes all batches sequentially, throttles and freezes target identity',async()=>{
  const ctrl=new AbortController(),calls=[],progress=[];let time=0;
  await runFansBatches({target:'original_handle',batches:planFansBatches(Array.from({length:13},(_,i)=>''+i)),signal:ctrl.signal,
    request:async b=>{calls.push(b);return response('123450');},now:()=>time,wait:async ms=>{time+=ms;},onProgress:p=>progress.push(p)});
  assert.equal(calls.length,3);assert.equal(calls[0].target,'original_handle');
  assert.equal(calls[1].target,'https://www.douyin.com/user/MS4wLjABabcdefghijk');
  assert.ok(time>=21000);assert.deepEqual(progress.at(-1),{state:'completed',processed:13,total:13});
});
test('changed target or platform failure stops remaining batches',async()=>{
  const batches=planFansBatches(Array.from({length:13},(_,i)=>''+i));let calls=0,accepted=0;
  await assert.rejects(runFansBatches({target:'x',batches,signal:new AbortController().signal,
    request:async()=>response(++calls===1?'123450':'999990'),wait:async()=>{},onBatch:()=>accepted++}),/身份发生变化/);
  assert.equal(calls,2);assert.equal(accepted,1);
  calls=0;
  await assert.rejects(runFansBatches({target:'x',batches,signal:new AbortController().signal,
    request:async()=>{calls++;throw Error('平台限流');}}),/平台限流/);
  assert.equal(calls,1);
});
test('cancel while waiting does not start another batch',async()=>{
  const ctrl=new AbortController();let calls=0;
  await assert.rejects(runFansBatches({target:'x',batches:planFansBatches(['a','b','c','d','e','f']),signal:ctrl.signal,
    request:async()=>{calls++;return response('123450');},wait:async()=>{ctrl.abort();}}),{name:'AbortError'});
  assert.equal(calls,1);
  await assert.rejects(pauseFansQuery(10000,ctrl.signal),{name:'AbortError'});
});
test('icons light only for true, dark only for explicit false; absent status stays distinct',()=>{
  assert.equal(entitlementState(true),'on');assert.equal(entitlementState(false),'off');
  for(const value of [null,undefined,0,'false'])assert.equal(entitlementState(value),'unknown');
});
test('guardian uses checked current badge provenance and describes badge evidence accurately',()=>{
  const active={star_guard_badge:true,star_guard_badge_source:'matching_profile_badges',star_guard_badge_reason:'matching_guard_badges'};
  assert.equal(starGuardPresentation(active).state,'on');
  assert.equal(starGuardPresentation(active).description,'未到期');
  const expired={...active,star_guard_badge:false,star_guard_badge_reason:'matching_plain_badges'};
  assert.equal(starGuardPresentation(expired).state,'off');
  assert.match(starGuardPresentation(expired).detail,/长期到期/);
  const dim={...expired,star_guard_badge_reason:'matching_dim_guard_badges'};
  assert.equal(starGuardPresentation(dim).state,'off');
  assert.equal(starGuardPresentation(dim).description,'已到期');
  assert.equal(starGuardPresentation(dim).variant,'dim');
  assert.match(starGuardPresentation(dim).detail,/推定已到期/);
  for(const row of [{star_guard:true},{...active,star_guard_badge:1},{...active,star_guard_badge_source:null},
    {...active,star_guard_badge_reason:'badge_disagreement'},{}])assert.equal(starGuardPresentation(row).state,'unknown');
});
test('actual badge images require a checked level and public source, not arbitrary URLs',()=>{
  const row={state:'found',level:18,badge_icon_url:'https://p3-webcast.douyinpic.com/img/webcast/fansclub_level_v6_18.png~tplv-obj.image'};
  assert.equal(badgeImageUrl(row),row.badge_icon_url);
  for(const change of [{state:'unknown'},{level:15},{level:'18'},{badge_icon_url:'https://evil.example/a.png'},
    {badge_icon_url:row.badge_icon_url+'?token=anything'},{badge_icon_url:'javascript:alert(1)'}])assert.equal(badgeImageUrl({...row,...change}),'');
});

test('guardian illustration uses checked state and lamp grade; decoration never changes eligibility',()=>{
  const row={state:'found',level:18,star_guard_badge:true,star_guard_badge_source:'matching_profile_badges',
    star_guard_badge_reason:'matching_guard_badges',badge_icon_url:'https://p3-webcast.douyinpic.com/img/webcast/star_guard_advanced_badge_18_xmp.png~tplv-obj.image',
    lamp_icon_url:'https://p3-webcast.douyinpic.com/img/webcast/fansclub_level_v6_18.png~tplv-obj.image'};
  assert.equal(badgeImageUrl(row),row.lamp_icon_url);
  assert.equal(guardMedalImageUrl(row),row.badge_icon_url);
  const off={...row,star_guard_badge:false,star_guard_badge_reason:'matching_plain_badges'};
  assert.match(guardMedalImageUrl(off),/badge_18_xmp/);
  for(const change of [{state:'unknown'},{level:'18'},{level:1000},{star_guard_badge_source:null},{star_guard_badge_reason:'bad'},
    {badge_icon_url:'https://evil.example/star_guard_advanced_badge_18_xmp.png'}])assert.equal(guardMedalImageUrl({...row,...change}),'');
  assert.equal(starGuardPresentation({...row,star_guard_badge:null,star_guard_badge_reason:'bad'}).state,'unknown');
});
