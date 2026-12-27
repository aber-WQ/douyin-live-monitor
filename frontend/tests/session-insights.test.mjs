import test from 'node:test';
import assert from 'node:assert/strict';
import {detailTrendData, observationRate, onlineChange, recentLikeRate} from '../src/session-insights.mjs';
import {COLUMNS,DEFAULT_COLUMNS,watchedRanks,workbenchLayout,workbenchRows} from '../src/workbench.mjs';
import {DEFAULT_VALUATION} from '../src/valuation.mjs';

test('estimated income sorts real cents and keeps unknown income out of totals',()=>{
  const valuation={...DEFAULT_VALUATION,effective_tax_percent:'10'};
  const rows=[{id:'missing',today_gifts:{known_diamonds:0,quantity:2,unpriced_quantity:2}},
    {id:'known',today_gifts:{known_diamonds:100000,quantity:4,unpriced_quantity:1}},
    {id:'review',today_gifts:{known_diamonds:1000000,quantity:4,counts_need_review:true}}];
  assert.equal(COLUMNS.incomeBeforeTax.value(rows[1],null,valuation),500000n);
  assert.equal(COLUMNS.incomeAfterTax.value(rows[1],null,valuation),450000n);
  assert.equal(COLUMNS.incomeAfterTax.value(rows[1],null,DEFAULT_VALUATION),null);
  const layout=workbenchLayout({filters:{sort:'incomeAfterTax'}});
  assert.deepEqual(workbenchRows(rows,layout.filters,watchedRanks(),valuation).map(row=>row.id),['known','missing','review']);
  assert.equal(Object.keys(COLUMNS).length,35);
  for(const key of ['onlineChange','onlineRate','likeSpeed','entrySpeed','incomeBeforeTax','incomeAfterTax'])
    assert.equal(DEFAULT_COLUMNS.includes(key),false);
});

test('unknown intervals, offline values and real zero are distinct',()=>{
  const row={enabled:true,stream_status:'live',online_changes:{5:{delta:0,percent:0}},recent_likes:{per_minute:0}};
  assert.equal(onlineChange(row).delta,0);
  assert.equal(onlineChange({...row,online_stale:true}),null);
  assert.equal(recentLikeRate(row).per_minute,0);
  assert.equal(recentLikeRate({...row,stream_status:'offline'}),null);
  assert.equal(observationRate(null,60),null);
  assert.equal(observationRate(100,0),null);
  assert.equal(observationRate(25,50),30);
});

test('detail trends preserve gaps, tier boundaries, peaks and exact last sample',()=>{
  const points=[{at:100,room_id:'A',interval_seconds:300,online:77,continuous_from:11},
    {at:370,room_id:'A',interval_seconds:60,online:85,continuous_from:11},
    {at:410,room_id:'A',popularity:1000,interval_seconds:60},
    {at:428,room_id:'A',online:135},{at:438,room_id:'A',online:null},
    {at:448,room_id:'A',online:0},{at:510,room_id:'A',online:90}];
  const data=detailTrendData(points,'online');
  assert.deepEqual(data.peak,[428000,135]);
  assert.deepEqual(data.last,[510000,90]);
  assert.deepEqual(data.resolutions,[[10,10],[60,60],[300,300]]);
  assert.deepEqual(data.line.filter(([,value])=>value===null),[[235000,null],[399000,null],[438000,null],[479000,null]]);
  assert.ok(data.line.some(([,value])=>value===0));
});

test('detail supporter trend uses only observed values and breaks on gaps and hour changes',()=>{
  const points=[
    {at:3590,room_id:'a',hour_start:0,supporters:700},
    {at:3600,room_id:'a',hour_start:3600,supporters:0},
    {at:3610,room_id:'a',hour_start:3600,supporters:15,gap_supporters:true},
    {at:3620,room_id:'a',hour_start:3600,supporters:null},
    {at:3630,room_id:'b',hour_start:3600,supporters:35}
  ];
  const {line,peak,last}=detailTrendData(points,'supporters');
  assert.deepEqual(line.map(p=>p[1]),[700,null,0,null,15,null,null,35]);
  assert.deepEqual(peak,[3590000,700]);
  assert.deepEqual(last,[3630000,35]);
});
