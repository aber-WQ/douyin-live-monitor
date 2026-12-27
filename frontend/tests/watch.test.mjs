import test from 'node:test';
import assert from 'node:assert/strict';
import {watchEngine} from '../src/watch.mjs';
const rules={enabled:true,live:true,pk:true,online:200,cooldown:60,supporters:100,popularity:1000,stale:true,rank:3,score:10000};
function make(){
  const engine=watchEngine();
  return (t,props={},epoch=1)=>{
    const row={id:'a',room_id:'1',anchor_id:'900',enabled:true,nickname:'A',stream_status:'live',
      hour_start:Math.floor(t/3600)*3600,online_at:t,supporters_at:t,popularity_value_at:t,online:100,supporters:100,...props};
    return engine([row],{hour:new Map([['900:1',props.rank||6]]),top:new Map()},t,epoch,rules).map(e=>e.kind);
  };
}
test('alert baselines exclude replay, same-hour source changes and gaps',()=>{
 const step=make();
 assert.deepEqual(step(7100),[]);
 assert.deepEqual(step(7101,{supporters:220,online:200,rank:3}).sort(),['online','rank','supporters']);
 assert.deepEqual(step(7102),[]);
 assert.deepEqual(step(7103,{supporters:230,online:240}),[]);
 assert.deepEqual(step(7180,{supporters:1234,online:230}),[]);
 assert.deepEqual(step(7201,{supporters:2000}),[]);
 assert.deepEqual(step(7202,{supporters:2400,supporters_source:'other'}),[]);
 assert.deepEqual(step(7203,{supporters:3000},2),[]);
 assert.deepEqual(step(7204,{supporters:4000,room_id:'2'},2),[]);
});
test('start, pk points, finish, threshold signals and stop',()=>{
 const step=make();
 const pk=(state,value)=>({current:{anchor_id:'900',battle_id:'77',own_score:value,state,players:[{anchor_id:'900',score:{value}}]}});
 step(4000,{stream_status:'offline'});
 assert.deepEqual(step(4001),['start']);
 assert.deepEqual(step(4002,{pk:pk('active','500')}),['pk']);
 assert.deepEqual(step(4003,{pk:pk('active','10000')}),['score']);
 assert.deepEqual(step(4004,{pk:pk('finished','10000')}),['finish']);
 assert.deepEqual(step(4005,{watch_signals:{gift:[4004,500]}}),['gift']);
 assert.deepEqual(step(4006,{stream_status:'offline'}),['stop']);
});
