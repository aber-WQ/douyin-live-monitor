import React,{useEffect,useRef,useState} from 'react';
import {number} from './formatting.mjs';
import {giftCollectionPlaceholder} from './live-status.mjs';
import {giftFeedbackChanges} from './gift-activity.mjs';

const EMPTY=[];
function GiftPulseSlot({pulses,label=''}){
  return <span className="gift-pulse-slot">
    {pulses.length>0&&<span className="new-gift"
      key={pulses.map(p=>`${p.id}:${p.at}`).join(':')}
      title={pulses.map(p=>`${p.name} +${number(p.quantity)}`).join('，')}>
      {label&&label+' '}+{number(pulses.reduce((total,p)=>total+p.quantity,0))}
    </span>}
  </span>;
}

export function GiftList({row,onOpen,epoch}){
  const gifts=row.gifts||EMPTY,previous=useRef(null),[pulses,setPulses]=useState([]);
  const day=row.gift_day||row.today_gifts?.day||row.gift_activity?.day||'';
  const activity=row.gift_activity;
  const context=`${epoch}:${row.gift_scope}:${activity?.epoch||'legacy'}`;
  useEffect(()=>{
    const before=previous.current;
    const next={context,gifts,epoch,day,scope:row.gift_scope,activity};
    previous.current=next;
    if(!before||before.context!==context||epoch==null){setPulses([]);return;}
    const changes=giftFeedbackChanges(before,next);
    if(changes.length){
      const at=performance.now();
      setPulses(old=>[...(before.day===day?old:[]).filter(p=>at-p.at<8000&&!changes.some(c=>c.id===p.id)),...changes.map(c=>({...c,at}))].slice(-256));
    }else if(before.day!==day)setPulses([]);
  },[gifts,context,epoch,day,activity,row.gift_scope]);
  useEffect(()=>{
    if(!pulses.length)return;
    const timer=setTimeout(()=>setPulses(old=>old.filter(p=>performance.now()-p.at<8000)),
      Math.max(10,8000-(performance.now()-pulses[0].at)));
    return()=>clearTimeout(timer);
  },[pulses]);
  if(!gifts.length&&!pulses.length)return <span className="muted">{giftCollectionPlaceholder(row)}</span>;
  const shown=gifts.slice(0,2),extra=pulses.filter(p=>!shown.some(g=>String(g.gift_id)===p.id));
  const more=gifts.length>shown.length;
  return <button className="gift-preview" onClick={()=>onOpen(row.id)} aria-label={`查看${row.nickname}的全部礼物`}>
    {!shown.length&&<span className="gift-line">
      <span>{pulses.length===1?pulses[0].name:'新增礼物'}</span><GiftPulseSlot pulses={pulses}/>
    </span>}
    {shown.map((gift,index)=>{
      const current=pulses.filter(p=>p.id===String(gift.gift_id));
      // Receipts may arrive before the preview refreshes. Reuse an existing row
      // for those pulses when the preview has no remainder row yet.
      const combined=!more&&index===shown.length-1&&extra.length>0;
      const label=combined?(current.length?'合计':'其他'):'';
      const quantity=number(gift.quantity),senders=number(gift.senders);
      return <span className="gift-line" key={`${gift.gift_id}-${gift.gift_name}`}>
        <span title={`${gift.gift_name} ${quantity} 个 / ${senders} 人`}>{gift.gift_name} <b>{quantity}</b> 个 / <b>{senders}</b> 人</span>
        <GiftPulseSlot pulses={combined?[...current,...extra]:current} label={label}/>
      </span>;
    })}
    {more&&<span className="gift-line more-gifts">
      <span>{extra.length===1?extra[0].name:<>另有 {gifts.length-shown.length} 种礼物 <i className="bi bi-chevron-right" aria-hidden="true"/></>}</span>
      <GiftPulseSlot pulses={extra}/>
    </span>}
  </button>;
}
