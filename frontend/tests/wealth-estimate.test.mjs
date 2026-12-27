import test from 'node:test';
import assert from 'node:assert/strict';
import {wealthEstimate} from '../src/wealth-estimate.mjs';

test('达级参考是当前财富等级对应的累计抖币折算值', () => {
  assert.deepEqual(wealthEstimate(30), {coins:60000, yuan:6000});
  assert.equal(wealthEstimate(1).yuan, 0.1);
  assert.equal(wealthEstimate(40).yuan, 70000);
  assert.equal(wealthEstimate(48).yuan, 260000);
  assert.equal(wealthEstimate(60).yuan, 1800000);
  assert.equal(wealthEstimate(75).yuan, 20000000);
  for (let i=2;i<=75;i++) assert.ok(wealthEstimate(i).coins > wealthEstimate(i-1).coins);
});

test('缺失、未达级、非整数及表外等级均不显示金额', () => {
  for (const level of [null,undefined,0,-1,30.1,NaN,'30',false,76,100]) {
    assert.equal(wealthEstimate(level), null);
  }
});
