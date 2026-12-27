import assert from 'node:assert/strict';
import {test} from 'node:test';
import {DEFAULT_COLUMNS,workbenchLayout,workbenchRows,watchedRanks,rowRanks} from '../src/workbench.mjs';

test('restores a valid compact workspace and clamps corrupted preferences',()=>{
  assert.deepEqual(workbenchLayout(null,true).columns,DEFAULT_COLUMNS);
  assert.equal(workbenchLayout(null,true).collapsed.charts,true);
  const value=workbenchLayout({mode:'boards',split:144,widths:{identity:3,likes:500},columns:['likes','likes','uv'],
    order:['online','likes','bad'],filters:{sort:'pkScore',direction:'asc'}});
  assert.deepEqual(value.columns,['likes']);
  assert.equal(value.split,72);
  assert.equal(value.widths.identity,184);
  assert.equal(value.mode,'boards');
  assert.deepEqual(value.order.slice(0,2),['online','likes']);
  assert.equal(value.filters.direction,'asc');
});

test('searches notes and tags and sorts actual numeric and PK values with unknowns last',()=>{
  const rows=[{id:'a',nickname:'一',favorite:true,tags:'["回访"]',enabled:true,popularity:2,pk:{current:{state:'active',own_score:'9007199254740993'}}},
    {id:'b',nickname:'二',favorite:true,note:'重点回访',enabled:true,popularity:10,pk:{current:{state:'active',own_score:'9007199254740992'}}},
    {id:'c',nickname:'三',favorite:true,note:'回访',enabled:true,popularity:200,popularity_stale:true,pk:{current:{state:'active'}}}];
  const ranks=watchedRanks({});
  const filters={query:'回访',status:'favorite',sort:'popularity',direction:'desc'};
  assert.deepEqual(workbenchRows(rows,filters,ranks).map(r=>r.id),['b','a','c']);
  assert.deepEqual(workbenchRows(rows,{...filters,sort:'pkScore'},ranks).map(r=>r.id),['a','b','c']);
  assert.deepEqual(workbenchRows(rows,{...filters,direction:'asc'},ranks).map(r=>r.id),['a','b','c']);
});

test('rank identity and hour freshness never attach a different live room',()=>{
  const boards={popularity:[{rank:7,anchor_id:'1',room_id:'4'}],top100:[{rank:5,anchor_id:'1'}]};
  assert.deepEqual(rowRanks({enabled:true,anchor_id:'1',room_id:'4'},watchedRanks(boards)),{hour:7,top:5});
  assert.equal(rowRanks({enabled:true,anchor_id:'1',room_id:'5'},watchedRanks(boards)).hour,undefined);
  assert.equal(rowRanks({enabled:true,anchor_id:'1',room_id:'4'},watchedRanks({...boards,popularity_historical:true})).hour,undefined);
});
