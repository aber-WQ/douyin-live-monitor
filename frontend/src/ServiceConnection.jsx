import React,{memo,useEffect,useState} from 'react';
import {clock} from './formatting.mjs';

// Keep the clock's one-second renders inside this small component. It must
// never drive chart/table renders, platform requests or proof of collection.
export const ServiceConnection=memo(function ServiceConnection({serverTime,lastDataTime}){
  const [,setNow]=useState(()=>performance.now());
  useEffect(()=>{
    let timer;
    const tick=()=>setNow(performance.now());
    const visible=()=>{
      clearInterval(timer);
      if(!document.hidden){tick();timer=setInterval(tick,1000);}
    };
    visible();document.addEventListener('visibilitychange',visible);
    return()=>{clearInterval(timer);document.removeEventListener('visibilitychange',visible);};
  },[]);
  return <div className="service-times" aria-label="数据时间">
    <span title="最近一次有效采集或榜单观测">最近有效数据 <time aria-label="最后有效数据时间">{clock(lastDataTime)}</time></span>
    <span title="本机后台与页面同步">服务同步 <time aria-label="服务同步时间">{clock(serverTime)}</time></span>
    <span>北京时间 <time aria-label="北京时间">{clock(Date.now()/1000)}</time></span>
  </div>;
});
