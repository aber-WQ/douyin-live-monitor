import React,{memo,useEffect,useRef,useState} from 'react';
import {growthTransition} from './metric-growth.mjs';
import './metric-growth.css';

export const GrowthValue=memo(function GrowthValue({value,scope,epoch,at,active=true,children}){
  const baseline=useRef(null),timer=useRef(null);
  const [growing,setGrowing]=useState(false);
  useEffect(()=>{
    const result=growthTransition(baseline.current,{value,scope,epoch,at,active});
    baseline.current=result.baseline;
    if(result.grew){
      setGrowing(true);clearTimeout(timer.current);
      timer.current=setTimeout(()=>setGrowing(false),950);
    }else if(result.reset){clearTimeout(timer.current);setGrowing(false);}
  },[value,scope,epoch,at,active]);
  useEffect(()=>()=>clearTimeout(timer.current),[]);
  return <span className={`metric-growth${growing?' is-growing':''}`}>{children}</span>;
});
