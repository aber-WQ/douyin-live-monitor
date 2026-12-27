// Deltas use already stored, deduplicated quantities. A new connection/scope/
// room establishes its own baseline in GiftList; snapshots are never income.
export function giftQuantityChanges(before,after){
  const totals=rows=>{
    const map=new Map();
    for(const row of rows){
      if(row.gift_id==null||!Number.isSafeInteger(row.quantity)||row.quantity<0)continue;
      const id=String(row.gift_id),old=map.get(id);
      map.set(id,{id,name:row.gift_name||'礼物',quantity:(old?.quantity||0)+row.quantity});
    }
    return map;
  };
  const old=totals(before),current=totals(after),changes=[];
  for(const [id,row] of current){
    const delta=row.quantity-(old.get(id)?.quantity||0);
    if(Number.isSafeInteger(delta)&&delta>0)changes.push({...row,quantity:delta});
  }
  return changes;
}

export function giftFeedbackChanges(before,after){
  if(!before||after.epoch==null||before.epoch!==after.epoch||before.scope!==after.scope)return [];
  const current=after.activity,old=before.activity;
  if(current){
    if(!old||current.epoch!==old.epoch||current.scope!==after.scope||!Array.isArray(current.totals)||!Array.isArray(old.totals)||
      !Number.isSafeInteger(current.sequence)||!Number.isSafeInteger(old.sequence)||current.sequence<old.sequence||current.day!==after.day||
      (old.day&&current.day<old.day))return [];
    const previous=new Map((old.day===current.day?old.totals:[]).map(r=>[String(r.gift_id),r]));
    const changes=[];
    for(const row of current.totals){
      if(!Number.isSafeInteger(row.quantity)||row.quantity<0||!Number.isSafeInteger(row.sequence)||row.sequence<=old.sequence)continue;
      const prior=previous.get(String(row.gift_id));
      const same=prior&&prior.first_sequence===row.first_sequence;
      if(!same&&row.first_sequence<=old.sequence)continue;
      const delta=row.quantity-(same?prior.quantity:0);
      if(Number.isSafeInteger(delta)&&delta>0)changes.push({id:String(row.gift_id),name:row.name||'礼物',quantity:delta});
    }
    return changes;
  }
  if(old)return [];
  // Legacy/synthetic snapshots lack committed receipt watermarks. Never use
  // room/session changes as a proxy for a day's new income.
  if(before.day&&after.day&&after.day<before.day)return [];
  return giftQuantityChanges(before.day&&after.day&&before.day!==after.day?[]:before.gifts,after.gifts);
}
