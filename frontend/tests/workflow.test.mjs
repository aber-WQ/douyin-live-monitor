import test from 'node:test';
import assert from 'node:assert/strict';
import {csvText,endDateInclusive} from '../src/workflow.mjs';
import {initialWorkspace,workbenchRows,workbenchLayout,watchedRanks} from '../src/workbench.mjs';
const filtered=(rows,changes)=>workbenchRows(rows,{...workbenchLayout().filters,...changes},watchedRanks());
test('new workspace presets never override saved columns',()=>{
 const preset=workbenchLayout(initialWorkspace(911));
 assert.ok(preset.columns.includes('supporters'));
 assert.ok(preset.columns.includes('giftStatus'));
 const saved=workbenchLayout({...preset,widths:{identity:299},columns:['topRank','giftValue']});
 assert.deepEqual(saved.columns,['topRank','giftValue']);
 assert.equal(saved.widths.identity,299);
 assert.ok(workbenchLayout(initialWorkspace(1920)).columns.length>preset.columns.length);
});
test('filters and value sorting leave saved order and unknown values intact',()=>{
 const rows=[{id:'a',nickname:'甲',group_name:'语音厅',enabled:true,status:'live',today_gifts:{quantity:1,unpriced_quantity:1,known_diamonds:0}},{id:'b',nickname:'乙',group_name:'',enabled:false,today_gifts:{quantity:1,unpriced_quantity:0,known_diamonds:100}}];
 assert.deepEqual(filtered(rows,{sort:'giftValue'}).map(x=>x.id),['b','a']);assert.deepEqual(rows.map(x=>x.id),['a','b']);
 assert.deepEqual(filtered(rows,{query:'语音',sort:'manual'}).map(x=>x.id),['a']);assert.equal(filtered(rows,{status:'paused',sort:'manual'})[0].id,'b');
});
test('CSV supports Chinese Excel and quotes while preventing spreadsheet formulas',()=>{
 const text=csvText(['姓名','数值'],[['=SUM(A1)','a,"b'],[' @cmd',12],[null,0]]);
 assert.ok(text.startsWith('\ufeff'));assert.ok(text.includes('"\'=SUM(A1)"'));assert.ok(text.includes('"\' @cmd"'));assert.ok(text.includes('"a,""b"'));assert.ok(text.endsWith('"","0"'));
});
test('inclusive display dates preserve backend exclusive boundary across years',()=>{
 assert.equal(endDateInclusive('2026-01-01'),'2025-12-31');assert.equal(endDateInclusive('2024-03-01'),'2024-02-29');
});
test('gift waiting filter stays independent of ordinary live status',()=>{
 const rows=[{id:'guest',enabled:true,stream_status:'live',gift_status:'disabled'},
  {id:'wait',enabled:true,stream_status:'live',gift_status:'waiting_capacity'},
  {id:'collect',enabled:true,stream_status:'live',gift_status:'collecting'}];
 assert.deepEqual(filtered(rows,{status:'live',sort:'manual'}).map(r=>r.id),['guest','wait','collect']);
 assert.deepEqual(filtered(rows,{status:'waiting_capacity',sort:'manual'}).map(r=>r.id),['wait']);
});

test('shared formatters match complete Beijing values across the date boundary',async()=>{
 const {clock,dateTime,number}=await import('../src/formatting.mjs');
 for(const at of [1,1797177599.9,1797177600,1797177605,1797190000]){
   const date=new Date(at*1000),options={timeZone:'Asia/Shanghai',hour12:false};
   assert.equal(dateTime(at),date.toLocaleString('zh-CN',options));
   assert.equal(clock(at),date.toLocaleTimeString('zh-CN',options));
 }
 assert.equal(clock(null),'—');assert.equal(dateTime('bad'),'—');
 assert.equal(number(0),'0');assert.equal(number(1234567.8),'1,234,567.8');
});
