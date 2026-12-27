import test from 'node:test';
import assert from 'node:assert/strict';
import {giftFeedbackChanges} from '../src/gift-activity.mjs';
const state=(sequence,totals,day='2026-11-27',epoch=1,scope='anchor')=>({epoch,day,scope,gifts:[],
  activity:{epoch:'worker',sequence,day,scope,totals:totals.map(([id,n,first,last])=>({gift_id:id,name:'礼物'+id,quantity:n,first_sequence:first,sequence:last}))}});
test('committed watermarks show simultaneous gift types and repeated equal increments',()=>{
  const a=state(1,[['1',1,1,1]]),b=state(4,[['1',6,1,4],['2',3,2,2],['3',10,3,3]]);
  assert.deepEqual(giftFeedbackChanges(a,b).map(r=>[r.id,r.quantity]),[['1',5],['2',3],['3',10]]);
  const c=state(5,[['1',11,1,5],['2',3,2,2],['3',10,3,3]]);
  assert.equal(giftFeedbackChanges(b,c)[0].quantity,5);assert.deepEqual(giftFeedbackChanges(c,c),[]);
});
test('first load, page resync, new worker and scope changes never animate old receipts',()=>{
  const a=state(10,[['1',99,1,10]]);
  assert.deepEqual(giftFeedbackChanges(null,a),[]);
  assert.deepEqual(giftFeedbackChanges(a,{...a,epoch:2}),[]);
  assert.deepEqual(giftFeedbackChanges(a,{...a,activity:{...a.activity,epoch:'new'}}),[]);
  assert.deepEqual(giftFeedbackChanges(a,state(11,[['1',100,1,11]],'2026-11-27',1,'room')),[]);
});
test('midnight continues receipt sequence with a zero daily baseline; earlier-day allocations do not flash',()=>{
  const before=state(1,[['1',1,1,1]],'2026-11-26'),after=state(2,[['1',98,2,2]]);
  assert.equal(giftFeedbackChanges(before,after)[0].quantity,98);
  assert.deepEqual(giftFeedbackChanges(after,{...after,gifts:[{gift_id:'1',quantity:200}]}),[]);
});
test('counter eviction only animates entries born after the last accepted sequence',()=>{
  const before=state(10,[['1',90,1,10]]);
  assert.equal(giftFeedbackChanges(before,state(12,[['1',2,12,12]]))[0].quantity,2);
  assert.deepEqual(giftFeedbackChanges(before,state(12,[['2',50,1,12]])),[]);
});
