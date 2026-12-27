import test from 'node:test';
import assert from 'node:assert/strict';
import {growthTransition} from '../src/metric-growth.mjs';
const sample={scope:'monitor:a:hour1:popularity',epoch:1,value:100,at:3601,active:true};
test('initial, reconnect, new hour and source change establish baselines',()=>{
  const first=growthTransition(null,sample);assert.equal(first.grew,false);
  for(const patch of [{epoch:2},{scope:'monitor:a:hour2:popularity'},{scope:'board:a:hour1:popularity'}])
    assert.equal(growthTransition(first.baseline,{...sample,value:500,at:3602,...patch}).grew,false);
});
test('only a fresh exact increase triggers growth; real zero is accepted',()=>{
  const start=growthTransition(null,{...sample,value:0}).baseline;
  assert.equal(growthTransition(start,{...sample,value:5,at:3602}).grew,true);
  assert.equal(growthTransition(sample,{...sample,at:3602}).grew,false);
  assert.equal(growthTransition(sample,{...sample,value:90,at:3602}).reset,true);
});
test('duplicates and late data cannot move the baseline or flash',()=>{
  for(const at of [3600,3601]){const r=growthTransition(sample,{...sample,value:500,at});assert.equal(r.grew,false);assert.equal(r.baseline,sample);}
});
test('unknown, stale, bootstrap and approximate values clear the baseline',()=>{
  for(const patch of [{value:null},{value:NaN},{value:'1万'},{value:1.5},{value:-1},{active:false},{epoch:null}]){
    const r=growthTransition(sample,{...sample,...patch});assert.equal(r.baseline,null);assert.equal(r.grew,false);
    assert.equal(growthTransition(r.baseline,{...sample,value:999,at:3605}).grew,false);
  }
});
