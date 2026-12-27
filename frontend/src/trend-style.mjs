import {palette} from './chart-palette.mjs';
const types=['solid','dashed','dotted'];
export function trendStyles(ids){
  const used=palette.map(()=>new Set()),result={};
  for(const id of [...new Set(ids)].sort()){
    let hash=2166136261;for(const ch of String(id))hash=Math.imul(hash^ch.charCodeAt(0),16777619)>>>0;
    // Use every hue before repeating one; reused hues get distinct strokes.
    let hue=hash%palette.length;
    const minimum=Math.min(...used.map(styles=>styles.size));
    while(used[hue].size>minimum)hue=(hue+1)%palette.length;
    let stroke=Math.floor(hash/palette.length)%types.length;
    while(used[hue].size<types.length&&used[hue].has(stroke))stroke=(stroke+1)%types.length;
    used[hue].add(stroke);
    result[id]={color:palette[hue],type:types[stroke],width:2.5};
  }
  return result;
}
export function trendDifferences(rows){
  const base=rows.find(r=>Number.isFinite(r.value)&&r.at!=null);
  return rows.map(r=>({...r,reference:base?.name??null,
    difference:base&&r.at===base.at&&Number.isFinite(r.value)?r.value-base.value:null}));
}
