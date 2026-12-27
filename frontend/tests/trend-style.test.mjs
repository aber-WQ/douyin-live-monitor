import test from 'node:test';
import assert from 'node:assert/strict';
import {trendStyles,trendDifferences} from '../src/trend-style.mjs';
test('twenty lines have distinct color/type combinations regardless of input ordering',()=>{
  const ids=Array.from({length:20},(_,i)=>`streamer-${i}`),styles=trendStyles(ids);
  assert.equal(new Set(Object.values(styles).map(x=>x.color+x.type)).size,20);
  assert.deepEqual(styles,trendStyles(ids.toReversed()));
});
test('differences require actual values at the same sample time',()=>{
  const r=trendDifferences([{name:'A',value:100,at:10},{name:'B',value:90,at:10},{name:'C',value:1000,at:9},{name:'D',value:null,at:10}]);
  assert.deepEqual(r.map(x=>x.difference),[0,-10,null,null]);assert.equal(r[1].reference,'A');
});
