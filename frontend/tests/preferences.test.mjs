import test from 'node:test';
import assert from 'node:assert/strict';
import {readPreference, writePreference, validSelection, validFlag, resetPreferences} from '../src/preferences.mjs';

test('corrupt or wrong-shaped chart preferences fall back, valid empty selection survives', () => {
  for (const raw of ['{}', '42', '"abc"', '[1]', 'invalid', '[null]']) {
    assert.equal(readPreference('chart-streamers', null, validSelection, {getItem: () => raw}), null);
  }
  assert.deepEqual(readPreference('chart-streamers', null, validSelection, {getItem: () => '[]'}), []);
  assert.deepEqual(readPreference('chart-streamers', null, validSelection, {getItem: () => '["host"]'}), ['host']);
  assert.equal(readPreference('compact-layout', true, validFlag, {getItem: () => '{}'}), true);
  assert.equal(readPreference('compact-layout', true, validFlag, {getItem: () => 'false'}), false);
});

test('denied storage and full quota are optional; reset touches only display keys', () => {
  const blocked = {getItem() {throw new Error('denied');}, setItem() {throw new Error('quota');}};
  assert.equal(readPreference('x', null, validSelection, blocked), null);
  assert.equal(writePreference('chart-streamers', [], blocked), false);
  const removed = []; resetPreferences({removeItem: key => removed.push(key)});
  assert.deepEqual(removed, ['chart-streamers', 'compact-layout', 'chart-collapsed', 'legacy-notice-hidden', 'monitor-workbench-v1']);
  assert.doesNotThrow(() => resetPreferences({removeItem() {throw new Error('denied');}}));
});

test('historical notice can stay hidden without modifying accounting data',()=>{
  const values=new Map(),storage={setItem:(k,v)=>values.set(k,v),getItem:k=>values.get(k)??null};
  writePreference('legacy-notice-hidden',true,storage);
  assert.equal(readPreference('legacy-notice-hidden',false,validFlag,storage),true);
  writePreference('legacy-notice-hidden',false,storage);
  assert.equal(readPreference('legacy-notice-hidden',true,validFlag,storage),false);
  assert.deepEqual([...values.keys()],['legacy-notice-hidden']);
});
