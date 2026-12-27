import React,{useCallback,useEffect,useMemo,useRef,useState} from 'react';
import {queryError} from './fans-query.mjs';

// Only the independent reference library is shared. Lookup targets/results stay
// inside the mounted query dialog and are never written to browser storage.
export function useFansLibrary(appToken){
  const [items,setItems]=useState([]),[loading,setLoading]=useState(true),[error,setError]=useState('');
  const [pending,setPending]=useState(new Set());
  const active=useRef(true),controllers=useRef(new Set());
  useEffect(()=>{
    active.current=true;
    return()=>{active.current=false;controllers.current.forEach(ctrl=>ctrl.abort());};
  },[]);
  useEffect(()=>{
    if(!appToken)return;
    const ctrl=new AbortController();setLoading(true);
    fetch('/api/fans/anchors',{signal:ctrl.signal,cache:'no-store'}).then(async response=>{
      const body=await response.json();if(!response.ok)throw Error(queryError(body));
      if(active.current){setItems(body.items);setError('');}
    }).catch(e=>{if(active.current&&e.name!=='AbortError')setError(e.message);})
      .finally(()=>{if(active.current&&!ctrl.signal.aborted)setLoading(false);});
    return()=>ctrl.abort();
  },[appToken]);
  const change=useCallback(async(path,method,body,signal)=>{
    const ctrl=new AbortController(),abort=()=>ctrl.abort();controllers.current.add(ctrl);
    if(signal?.aborted)ctrl.abort();else signal?.addEventListener('abort',abort,{once:true});
    try{
      const response=await fetch(path,{method,signal:ctrl.signal,headers:{'Content-Type':'application/json','X-App-Token':appToken},body:body?JSON.stringify(body):undefined});
      const data=await response.json();if(!response.ok)throw Error(queryError(data));
      if(active.current){setItems(data.items);setError('');}return data;
    }finally{controllers.current.delete(ctrl);signal?.removeEventListener('abort',abort);}
  },[appToken]);
  const add=useCallback(async(body,key)=>{
    setPending(previous=>new Set([...previous,key]));
    try{return await change('/api/fans/anchors','POST',body);}
    finally{if(active.current)setPending(previous=>new Set([...previous].filter(value=>value!==key)));}
  },[change]);
  return useMemo(()=>({items,loading,error,pending,change,add}),[items,loading,error,pending,change,add]);
}

export function FansLibraryShortcut({row,board,library,onError,compact=false}){
  const key=String(row.anchor_id||row.id||row.room_id||''),added=library.items.some(item=>String(item.anchor_id)===String(row.anchor_id));
  const payload=board?{board,...(row.anchor_id?{board_anchor_id:String(row.anchor_id)}:{board_room_id:String(row.room_id)})}:{streamer_id:row.id};
  const label=added?'已在灯牌库':'添加至灯牌库';
  return <button type="button" className={compact?'icon-button fans-library-shortcut':'text-button fans-library-shortcut'}
    disabled={added||library.loading||library.pending.has(key)||Boolean(board&&!row.anchor_id&&!row.room_id)}
    aria-label={`${row.nickname}${label}`} title={label}
    onClick={()=>library.add(payload,key).catch(e=>{if(e.name!=='AbortError')onError(e.message);})}>
    <i className={`bi bi-${added?'check2-circle':'gem'}`} aria-hidden="true"/>{!compact&&label}
  </button>;
}
