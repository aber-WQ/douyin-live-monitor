import test from 'node:test';
import assert from 'node:assert/strict';
import {fitMetrics} from '../src/column-fit.mjs';
import {COLUMNS,workbenchLayout,initialWorkspace} from '../src/workbench.mjs';

test('a saved layout has no lost, duplicated or reordered metrics at any viewport',()=>{
  const order=Object.keys(COLUMNS).reverse();
  const layout=workbenchLayout({columns:order,order,widths:{identity:320,online:258,pkScore:411}});
  const stable=JSON.stringify(layout);
  for(const available of [286,330,579,812,935,1220,1870,2440,8100]){
    for(const bulk of [false,true]){
      const {primary,additional,sizes,actions}=fitMetrics(layout,available,bulk);
      assert.deepEqual([...primary,...additional].sort(),[...order].sort());
      assert.deepEqual(primary,order.filter(k=>!additional.includes(k)));
      assert.deepEqual(additional,order.filter(k=>!primary.includes(k)));
      assert.ok(Object.values(sizes).reduce((a,b)=>a+b,actions)<=available);
      if(sizes.online)assert.equal(sizes.online,258);
    }
  }
  assert.equal(JSON.stringify(layout),stable);
});

test('default laptop fits the primary metrics in one line and keeps sorted values visible on narrower windows',()=>{
  const layout=workbenchLayout(initialWorkspace(1366));
  assert.deepEqual(fitMetrics(layout,1235).additional,[]);
  layout.filters.sort='likes';
  const constrained=fitMetrics(layout,580);
  assert.ok(constrained.primary.includes('likes'));
  assert.ok(constrained.additional.length>0);
});

test('identity, actions and gift tray remain accessible with only one selected field',()=>{
  const layout=workbenchLayout({columns:['gifts'],widths:{identity:420,gifts:325}});
  assert.deepEqual(fitMetrics(layout,352).additional,['gifts']);
  assert.deepEqual(fitMetrics(layout,1100).primary,['gifts']);
});
