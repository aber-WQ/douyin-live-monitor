import test from 'node:test';
import assert from 'node:assert/strict';
import { trendPoints, moveItem, signedGap, giftFlowNotice,giftRecoveryNotice, trendTooltipRows, gapNumber, applyStatePatch,canReconnectGifts,metricStale } from '../src/monitoring.mjs';
import { onlineReading } from '../src/monitoring.mjs';

test('staleness is boolean, never a numeric zero rendered by JSX for paused rows',()=>{
  assert.equal(metricStale({enabled:0,online_at:1},'online',400),false);
  assert.equal(metricStale({enabled:1,online_at:0},'online',400),false);
  assert.equal(metricStale({enabled:1,online_at:100},'online',400),true);
  assert.equal(metricStale({enabled:1,online_at:399},'online',400),false);
});

test('online reading preserves a genuine zero and identifies retained readings',()=>{
  const row={enabled:true,stream_status:'live',online:0,online_at:400};
  assert.deepEqual(onlineReading(row,420),{state:'fresh',value:0,at:400});
  assert.deepEqual(onlineReading({...row,online:3555},481),{state:'stale',value:3555,at:400});
  assert.deepEqual(onlineReading({...row,online_at:null},420),{state:'unknown',value:null,at:null});
  assert.deepEqual(onlineReading({...row,stream_status:'offline'},420),{state:'inactive',value:null,at:400});
});

test('gift recovery control only applies to an enabled, live lightweight room',()=>{
  const row={enabled:true,status:'live',transport:'message_ws',diagnostics:{last_packet_at:399,last_gift_message_at:100}};
  assert.equal(canReconnectGifts(row,400),true);
  for(const changed of [{transport:'browser'},{enabled:false},{status:'paused'},{transport:null}])assert.equal(canReconnectGifts({...row,...changed},400),false);
});

test('hour changes stay connected for popularity, supporters and online', () => {
  const points=[{at:1,room_id:'r',hour_start:1,popularity:20,online:8},{at:2,room_id:'r',hour_start:2,popularity:2,online:9}];
  assert.deepEqual(trendPoints(points,'popularity'),[[1000,20],[2000,2]]);
  assert.deepEqual(trendPoints(points,'online'),[[1000,8],[2000,9]]);
});
test('unknown, scene changes and collection gaps never become zero or joined lines', () => {
  const points=[{at:1,room_id:'a',online:0},{at:2,room_id:'a',online:null},{at:3,room_id:'b',online:3},{at:200,room_id:'b',online:9}];
  const output=trendPoints(points,'online');
  assert.equal(output[0][1],0);assert.equal(output.filter(p=>p[1]===null).length,3);
});
test('drag and keyboard ordering moves in both directions without duplicates', () => {
  assert.deepEqual(moveItem(['a','b','c'],'a','c'),['b','c','a']);
  assert.deepEqual(moveItem(['a','b','c'],'c','a'),['c','a','b']);
  assert.deepEqual(moveItem(['a','b'],'missing','a'),['a','b']);
});
test('neighbor gaps preserve unknown, zero and signed exact values', () => {
  assert.equal(signedGap(null),'无法精确比较');assert.equal(signedGap(0,'人'),'0人');
  assert.equal(signedGap(-1200),'−1,200');assert.equal(signedGap(8),'+8');
});

test('initial gifts do not hide a later quiet gift stream while other messages continue', () => {
  const row={enabled:true,status:'live',diagnostics:{since:100,connected_at:100,last_packet_at:399,last_gift_message_at:150}};
  assert.match(giftFlowNotice(row,400),/可能暂无送礼，也可能礼物下发中断/);
  assert.equal(giftFlowNotice({...row,status:'waiting_capacity'},400),'');
  assert.equal(giftFlowNotice({...row,enabled:false},400),'');
  assert.equal(giftFlowNotice({...row,diagnostics:{...row.diagnostics,last_gift_message_at:399}},400),'');
  assert.equal(giftFlowNotice({...row,diagnostics:{...row.diagnostics,last_packet_at:100}},400),'');
});

test('quiet notice distinguishes waiting for recovery from a protection budget',()=>{
  const row={enabled:true,status:'live',transport:'message_ws',diagnostics:{last_packet_at:399,last_gift_message_at:100},
    gift_recovery:{state:'observing',next_automatic_at:450,maximum_attempts:2}};
  assert.match(giftRecoveryNotice(row,400),/50 秒/);
  assert.match(giftRecoveryNotice({...row,gift_recovery:{...row.gift_recovery,state:'attempt_limit'}},400),/已达 2 次/);
  assert.equal(giftRecoveryNotice({...row,status:'paused'},400),'');
  assert.equal(giftRecoveryNotice({...row,transport:'browser'},400),'');
  assert.match(giftRecoveryNotice({...row,gift_recovery:null},400),/未提供/);
});

test('hover includes every selected streamer with independently timed samples and unknowns', () => {
 const series=[{id:'a',nickname:'A',points:[{at:100,online:10}]},{id:'b',nickname:'B',points:[{at:104,online:20}]},{id:'c',nickname:'C',points:[]}];
 assert.deepEqual(trendTooltipRows(series,'online',102).map(r=>r.value),[10,20,null]);
 assert.deepEqual(trendTooltipRows(series,'online',500).map(r=>r.value),[null,null,null]);
 assert.equal(gapNumber(130000),'130,000');assert.equal(gapNumber(null),'—');assert.equal(gapNumber(-20),'-20');assert.equal(gapNumber(0),'0');
});

test('incremental updates merge changed rows, clear retired fields, reorder and require contiguous frames', () => {
 const previous={seq:1,server_time:1,streamers:[{id:'a',gifts:[1],status:'live',diagnostics:{packets:2}},{id:'b'}]};
 const next=applyStatePatch(previous,{type:'state_patch',seq:2,streamers:[{id:'a',status:'paused',__unset:['diagnostics']},{id:'c',status:'live'}],removed:['b'],order:['c','a'],meta:{server_time:2}});
 assert.deepEqual(next.streamers.map(r=>r.id),['c','a']);assert.deepEqual(next.streamers[1].gifts,[1]);assert.equal(next.streamers[1].diagnostics,undefined);
 assert.throws(()=>applyStatePatch(next,{type:'state_patch',seq:4}),/重新同步/);
});
