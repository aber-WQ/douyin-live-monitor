import {useCallback,useEffect,useRef,useState} from 'react';
import {startMonitorConnection} from './monitor-connection.mjs';

export function useMonitorConnection(){
  const [data,setData]=useState(null);
  const [workbenchSettings,setWorkbenchSettings]=useState(null);
  const token=useRef(''),connection=useRef(null);
  useEffect(()=>{
    const active=startMonitorConnection({onBootstrap:result=>{token.current=result.token;setWorkbenchSettings(result.workbench_settings??null);},onData:setData,
      onConnected:()=>{},onError:()=>{},onReceivedAt:()=>{}});
    connection.current=active;
    return()=>{active.stop();if(connection.current===active)connection.current=null;};
  },[]);
  const api=useCallback(async(path,method='POST',body,{keepalive=false,signal,asBlob=false}={})=>{
    const response=await fetch(path,{method,headers:{'Content-Type':'application/json','X-App-Token':token.current},
      body:body===undefined?undefined:JSON.stringify(body),keepalive,signal});
    if(response.ok&&asBlob){
      if(!response.headers.get('content-type')?.startsWith('text/csv'))throw Error('导出失败，未收到 CSV 文件');
      return response.blob();
    }
    let result;
    try{result=await response.json();}
    catch(error){
      if(error.name==='AbortError')throw error;
      throw Error(response.ok?'本地服务返回的数据无法读取，请刷新重试':"本地服务暂时无法完成请求（"+response.status+"），请重试");
    }
    if(!response.ok)throw Error(typeof result.detail==='string'?result.detail:result.detail?.message||'操作未完成，请重试');
    return result;
  },[]);
  const connectionDiagnostics=useCallback(()=>connection.current?.diagnostics()||null,[]);
  const subscribeDetail=useCallback((id,senders=false)=>connection.current?.subscribeDetail(id,senders),[]);
  const subscribePK=useCallback(id=>connection.current?.subscribePK(id),[]);
  return {data,api,token,connectionDiagnostics,subscribeDetail,subscribePK,workbenchSettings};
}
