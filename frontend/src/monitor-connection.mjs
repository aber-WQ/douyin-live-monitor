import {applyStatePatch} from './monitoring.mjs';

// One local data connection per visible tab. Recovery never restarts a room
// collector. Callbacks from retired HTTP/WS attempts cannot replace new state.
export function startMonitorConnection({onBootstrap,onData,onConnected,onError,onReceivedAt,
  env=globalThis,document=globalThis.document,location=globalThis.location}) {
  const now=()=>env.performance.now();
  let stopped=false,generation=0,socket=null,controller=null,retry=null;
  let phase='idle',deadline=0,delay=1000,baseline=null,lastFrameAt=null,detailSubscription=null,pkSubscription=null;
  const sendSubscription=()=>{if(socket?.readyState===1)socket.send(JSON.stringify({type:'detail_subscription',...detailSubscription}));};
  const sendPK=()=>{if(socket?.readyState===1)socket.send(JSON.stringify({type:'pk_subscription',streamer_id:pkSubscription}));};
  const counters={attempts:0,opened:0,frames:0,bootstrap_timeouts:0,connect_timeouts:0,
    frame_timeouts:0,invalid_frames:0,sequence_gaps:0,last_close_code:null,last_failure:null};
  const clearRetry=()=>{if(retry!==null)env.clearTimeout(retry);retry=null;};
  function retire(){
    generation++;controller?.abort();controller=null;
    const old=socket;socket=null;
    if(old){old.onopen=null;old.onmessage=null;old.onclose=null;old.onerror=null;try{old.close();}catch{/* Already closed. */}}
    onConnected(false);
  }
  function recover(reason,code=null){
    counters.last_failure={reason_code:reason,at:Date.now()/1000};
    if(Number.isInteger(code)&&code>=1000&&code<=4999)counters.last_close_code=code;
    if(reason==='bootstrap_timeout')counters.bootstrap_timeouts++;
    if(reason==='connect_timeout')counters.connect_timeouts++;
    if(reason==='frame_timeout')counters.frame_timeouts++;
    if(reason==='invalid_frame')counters.invalid_frames++;
    if(reason==='sequence_gap')counters.sequence_gaps++;
    clearRetry();retire();
    if(stopped||document.hidden){phase=stopped?'stopped':'hidden';return;}
    phase='backoff';
    retry=env.setTimeout(connect,delay);delay=Math.min(delay*2,15000);
  }
  async function connect(){
    clearRetry();
    if(stopped||document.hidden)return;
    phase='bootstrap';deadline=now()+10000;const attempt=++generation;
    counters.attempts++;controller=new env.AbortController();
    try{
      const response=await env.fetch('/api/bootstrap',{signal:controller.signal,cache:'no-store'});
      if(!response.ok)throw Error();
      const result=await response.json();
      if(stopped||document.hidden||generation!==attempt)return;
      if(typeof result.token!=='string'||!Array.isArray(result.streamers))throw Error();
      controller=null;onBootstrap(result);onData({...result,client_connection_epoch:null});onError('');
      baseline=null;phase='connecting';deadline=now()+10000;
      const current=new env.WebSocket(`${location.protocol==='https:'?'wss':'ws'}://${location.host}/ws?protocol=2`);
      socket=current;
      const valid=()=>!stopped&&!document.hidden&&generation===attempt&&socket===current;
      current.onopen=()=>{if(!valid())return;counters.opened++;phase='synchronizing';deadline=now()+15000;if(detailSubscription)sendSubscription();if(pkSubscription)sendPK();};
      current.onmessage=event=>{
        if(!valid())return;
        let frame;
        try{
          frame=JSON.parse(event.data);
          if(!frame||!Number.isInteger(frame.seq)||frame.seq<1||
            !['state_full','state_patch'].includes(frame.type)||!Array.isArray(frame.streamers)||
            (baseline===null&&frame.type!=='state_full')||(baseline!==null&&frame.type!=='state_patch'))throw Error();
        }catch{recover('invalid_frame');return;}
        try{baseline=applyStatePatch(baseline,frame);}
        catch{recover('sequence_gap');return;}
        lastFrameAt=now();deadline=lastFrameAt+15000;phase='connected';delay=1000;
        counters.frames++;onData({...baseline,client_connection_epoch:attempt});onReceivedAt(lastFrameAt);onConnected(true);onError('');
      };
      current.onclose=event=>{if(valid())recover('socket_closed',event.code);};
      current.onerror=()=>{if(valid())recover('socket_error');};
    }catch{
      if(stopped||generation!==attempt||document.hidden)return;
      onError('页面数据暂时无法连接');recover('bootstrap_error');
    }
  }
  const visibility=()=>{clearRetry();retire();if(document.hidden)phase='hidden';else connect();};
  const watchdog=env.setInterval(()=>{
    if(stopped||document.hidden||now()<deadline)return;
    if(phase==='bootstrap')recover('bootstrap_timeout');
    else if(phase==='connecting')recover('connect_timeout');
    else if(phase==='synchronizing'||phase==='connected')recover('frame_timeout');
  },1000);
  document.addEventListener('visibilitychange',visibility);connect();
  return {
    stop(){stopped=true;clearRetry();env.clearInterval(watchdog);document.removeEventListener('visibilitychange',visibility);retire();phase='stopped';},
    reconnect(){if(stopped)return;clearRetry();retire();delay=1000;connect();},
    subscribeDetail(streamerId,includeSenders=false){detailSubscription={streamer_id:streamerId,include_senders:includeSenders,compact:true};sendSubscription();},
    subscribePK(streamerId){pkSubscription=streamerId;sendPK();},
    diagnostics(){return {scope:'current_browser_tab',phase,...counters,last_failure:counters.last_failure?{...counters.last_failure}:null,
      last_sequence:baseline?.seq??null,seconds_since_last_frame:lastFrameAt==null?null:Math.round(Math.max(0,now()-lastFrameAt)/100)/10};},
  };
}
