import {COLUMNS} from './workbench.mjs';

// Saved widths are preferences, never the minimum width of the viewport.
// An expanded row retains every selected field even on high-DPI displays.
const essential = ['status','online','popularity','supporters','giftStatus','pkState','pkScore','hourRank'];
export const columnWidth=(layout,key)=>layout.widths[key]||(key==='identity'?224:COLUMNS[key].width);
export function fitMetrics(layout,available,bulk=false){
  const keys=layout.order.filter(k=>layout.columns.includes(k));
  const space=Math.floor(available);
  const actions=space>=560?130:76;
  const identity=Math.min(columnWidth(layout,'identity')+(bulk?20:0),Math.max(170,space-actions-90));
  let remaining=space-actions-identity;
  const visible=new Set();
  const sizes={identity};
  // Show the sorted value where possible, retaining the user's visual order.
  // Absorb small overflows in default gutters before adding a whole extra line.
  const preferred=key=>Math.max(key==='gifts'?144:62,columnWidth(layout,key));
  const extra=keys.reduce((sum,key)=>sum+preferred(key),0)-remaining;
  const compactable=keys.filter(key=>!layout.widths[key]&&preferred(key)>=78&&key!=='gifts');
  const trim=extra>0&&extra<=compactable.length*8?Math.ceil(extra/compactable.length):0;
  const priority=[layout.filters.sort,...essential,...keys];
  for(const key of new Set(priority)){
    if(!keys.includes(key))continue;
    const width=preferred(key)-(compactable.includes(key)?trim:0);
    if(remaining<width)continue;
    visible.add(key);
    sizes[key]=width;
    remaining-=width;
  }
  return {primary:keys.filter(k=>visible.has(k)),additional:keys.filter(k=>!visible.has(k)),sizes,actions};
}
