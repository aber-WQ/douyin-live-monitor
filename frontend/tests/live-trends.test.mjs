import test from 'node:test';
import assert from 'node:assert/strict';
import {advanceLiveTrends,mergeLiveTrends} from '../src/live-trends.mjs';
const row=(at=101,value=10)=>({id:'a',enabled:true,room_id:'r',nickname:'主播',hour_start:0,popularity:value,supporters:3,popularity_at:at});
test('Only observed changes append: same values, duplicates and late frames never extend the curve',()=>{
  let s=advanceLiveTrends(null,[row()],1,101);const first=s.revision;
  s=advanceLiveTrends(s,[row(102)],1,102);assert.equal(s.revision,first);
  s=advanceLiveTrends(s,[row(101.5,30)],1,103);assert.equal(s.series.a.popularity.points.length,1);
  s=advanceLiveTrends(s,[row(103,12)],1,103);assert.deepEqual(s.series.a.popularity.points.map(p=>p.popularity),[10,12]);
  assert.equal(s.series.a.supporters.points.length,1);
});
test('Per-source timestamps, exact zero, unknown and stale values stay distinct',()=>{
  let s=advanceLiveTrends(null,[{...row(105,0),popularity_value_at:101,supporters_at:104}],1,105);
  assert.equal(s.series.a.popularity.points[0].at,101);assert.equal(s.series.a.supporters.points[0].at,104);
  s=advanceLiveTrends(s,[row(106,null)],1,106);assert.equal(s.series.a.popularity.points.at(-1).popularity,null);
  s=advanceLiveTrends(s,[row(107,999)],1,300);assert.equal(s.series.a.popularity.points.length,2);
});
test('A rounded popularity observation marks a gap and leaves supporter timestamps independent',()=>{
  let live=advanceLiveTrends(null,[{...row(101,10),popularity_value_at:101,supporters_at:101}],1,105);
  const changed={...row(117,null),popularity_value_at:101,popularity_approx_at:110,supporters:4,supporters_at:117};
  live=advanceLiveTrends(live,[changed],1,117);
  assert.deepEqual(live.series.a.popularity.points.map(p=>[p.at,p.popularity]),[[101,10],[110,null]]);
  assert.deepEqual(live.series.a.supporters.points.map(p=>[p.at,p.supporters]),[[101,3],[117,4]]);
  const missing=advanceLiveTrends(null,[{...row(117,10),supporters_at:117}],1,117);
  assert.equal(missing.series.a.popularity.points.length,0);
});
test('Room, hour, connection epoch, pause and selection changes clear only live memory',()=>{
  let s=advanceLiveTrends(null,[row()],1,101);
  for(const changed of [{...row(102,5),room_id:'next'},{...row(102,5),hour_start:3600}]){
    const next=advanceLiveTrends(s,[changed],1,102);assert.equal(next.series.a.popularity.points.length,1);
  }
  assert.equal(advanceLiveTrends(s,[row(102,5)],2,102).series.a.popularity.points.length,1);
  assert.deepEqual(advanceLiveTrends(s,[{...row(),enabled:false}],1,103).series,{});
  assert.deepEqual(advanceLiveTrends(s,[],1,103).series,{});
});
test('History replaces overlapping live points and metrics do not contaminate one another',()=>{
  const s=advanceLiveTrends(null,[row(102,15)],1,102);
  const history={from:0,to:100,bucket_seconds:30,series:[{id:'a',nickname:'主播',points:[{at:100,popularity:12,supporters:2}]}]};
  const merged=mergeLiveTrends(history,s,'popularity','current_hour',103);
  assert.deepEqual(merged.series[0].points.map(p=>p.popularity),[12,15]);assert.equal(merged.to,102);
  assert.equal(mergeLiveTrends({...history,to:104,series:[{id:'a',points:[{at:104,popularity:16}]}]},s,'popularity','current_hour',105).series[0].points.length,1);
  assert.equal(mergeLiveTrends(history,s,'online','15m',105),history);
  assert.deepEqual(history.series[0].points,[{at:100,popularity:12,supporters:2}]);
});
test('Live buffers are bounded even without successful historical reads',()=>{
  let s=null;for(let at=1;at<=1000;at++)s=advanceLiveTrends(s,[row(at,at)],1,at);
  assert.ok(s.series.a.popularity.points.length<=600);
  assert.equal(mergeLiveTrends({series:[]},s,'popularity','15m',1001).series[0].points.at(-1).popularity,1000);
});

test('Fresh real corrections descend; late old values never replace the current live tail',()=>{
  let s=advanceLiveTrends(null,[row(101,120)],1,101);
  s=advanceLiveTrends(s,[row(102,118)],1,102);
  s=advanceLiveTrends(s,[row(101.5,119)],1,103);
  const merged=mergeLiveTrends({to:100,series:[]},s,'popularity','current_hour',103);
  assert.deepEqual(merged.series[0].points.map(p=>p.popularity),[120,118]);
});

test('A late history sample from the old hour cannot cover a new confirmed point',()=>{
  const live=advanceLiveTrends(null,[{...row(3602,2),hour_start:3600}],1,3604);
  const history={to:3604,series:[{id:'a',points:[{at:3603,popularity:999,hour_start:0}]}]};
  assert.deepEqual(mergeLiveTrends(history,live,'popularity','current_hour',3604).series[0].points.map(p=>p.popularity),[2]);
});
