import test from 'node:test';
import assert from 'node:assert/strict';
import {startMonitorConnection} from '../src/monitor-connection.mjs';
import {giftQuantityChanges} from '../src/gift-activity.mjs';

function harness(fetcher){
  let time=0,next=1;const timers=new Map(),listeners=new Map(),sockets=[],data=[],status=[];
  const doc={hidden:false,addEventListener:(n,f)=>listeners.set(n,f),removeEventListener:n=>listeners.delete(n)};
  class Socket {
    constructor(){sockets.push(this);this.readyState=0;}
    send(message){(this.sent||=[]).push(JSON.parse(message));}
    close(){this.readyState=2;/* Emulate a close handshake that never completes. */}
    open(){this.readyState=1;this.onopen?.();}
    frame(value){this.onmessage?.({data:JSON.stringify(value)});}
  }
  const env={performance:{now:()=>time},AbortController,WebSocket:Socket,
    fetch:fetcher|| (async()=>({ok:true,json:async()=>({token:'synthetic',streamers:[]})})),
    setTimeout:(fn,ms)=>{const id=next++;timers.set(id,{fn,at:time+ms});return id;},
    setInterval:(fn,ms)=>{const id=next++;timers.set(id,{fn,at:time+ms,interval:ms});return id;},
    clearTimeout:id=>timers.delete(id),clearInterval:id=>timers.delete(id)};
  const conn=startMonitorConnection({env,document:doc,location:{protocol:'http:',host:'127.0.0.1'},
    onBootstrap:()=>{},onData:v=>data.push(v),onConnected:v=>status.push(v),onError:()=>{},onReceivedAt:()=>{}});
  const flush=async()=>{for(let i=0;i<12;i++)await Promise.resolve();};
  return {conn,sockets,data,status,flush,doc,
    async advance(ms){const end=time+ms;while(true){const entry=[...timers].filter(([,t])=>t.at<=end).sort((a,b)=>a[1].at-b[1].at)[0];
      if(!entry)break;const[id,t]=entry;time=t.at;if(t.interval)t.at+=t.interval;else timers.delete(id);t.fn();await flush();}time=end;await flush();},
    async visible(value){doc.hidden=!value;listeners.get('visibilitychange')?.();await flush();},
  };
}
const full=(n=1,q=2)=>({type:'state_full',seq:n,streamers:[{id:'a',gifts:[{gift_id:'1',gift_name:'玫瑰',quantity:q}],today_gifts:{known_diamonds:q*10}}]});
test('contiguous patches update gift quantities and today value; gaps resync without accepting bad totals',async()=>{
  const h=harness();await h.flush();const s=h.sockets[0];s.open();s.frame(full());
  s.frame({type:'state_patch',seq:2,streamers:[{id:'a',gifts:[{gift_id:'1',quantity:5}],today_gifts:{known_diamonds:50}}],removed:[],meta:{}});
  assert.equal(h.data.at(-1).streamers[0].today_gifts.known_diamonds,50);
  const old=h.data.length;s.frame({type:'state_patch',seq:4,streamers:[{id:'a',today_gifts:{known_diamonds:999}}],removed:[],meta:{}});
  assert.equal(h.data.length,old);assert.equal(h.conn.diagnostics().sequence_gaps,1);
  await h.advance(1000);h.sockets[1].open();h.sockets[1].frame(full(1,8));
  assert.equal(h.data.at(-1).streamers[0].today_gifts.known_diamonds,80);
  assert.notEqual(h.data.at(-1).client_connection_epoch,h.data[1].client_connection_epoch);h.conn.stop();
});
test('hanging bootstrap times out; its late response cannot replace the newer connection',async()=>{
  let late,calls=0;const h=harness(()=>++calls===1?new Promise(resolve=>{late=resolve;}):Promise.resolve({ok:true,json:async()=>({token:'new',streamers:[]})}));
  await h.advance(11000);assert.equal(h.sockets.length,1);assert.equal(h.conn.diagnostics().bootstrap_timeouts,1);
  late({ok:true,json:async()=>({token:'obsolete',streamers:[{id:'obsolete'}]})});await h.flush();
  assert.equal(h.sockets.length,1);assert.ok(h.data.every(d=>!d.streamers.some(r=>r.id==='obsolete')));h.conn.stop();
});
test('stuck connecting and stuck closing both recover without waiting for onclose',async()=>{
  const h=harness();await h.flush();await h.advance(11000);
  assert.equal(h.sockets.length,2);assert.equal(h.conn.diagnostics().connect_timeouts,1);
  h.sockets[1].open();h.sockets[1].frame(full());await h.advance(16000);
  assert.equal(h.sockets.length,3);assert.equal(h.conn.diagnostics().frame_timeouts,1);
  h.sockets[2].open();h.sockets[2].frame(full());assert.equal(h.status.at(-1),true);h.conn.stop();
});
test('hide during bootstrap cancels it; showing resumes even when old bootstrap has not settled',async()=>{
  let calls=0;const h=harness(()=>++calls===1?new Promise(()=>{}):Promise.resolve({ok:true,json:async()=>({token:'visible',streamers:[]})}));
  await h.visible(false);await h.advance(30000);assert.equal(calls,1);
  await h.visible(true);assert.equal(h.sockets.length,1);h.sockets[0].open();h.sockets[0].frame(full());
  assert.equal(h.conn.diagnostics().phase,'connected');h.conn.stop();
});
test('invalid frame never counts as freshness; retired socket callbacks cannot overwrite data',async()=>{
  const h=harness();await h.flush();const s=h.sockets[0];s.open();const obsolete=s.onmessage;
  s.frame({type:'state_full',seq:1,streamers:null});assert.equal(h.conn.diagnostics().frames,0);
  await h.advance(1000);h.sockets[1].open();h.sockets[1].frame(full());const count=h.data.length;
  obsolete({data:JSON.stringify(full(1,999))});assert.equal(h.data.length,count);
  assert.equal(h.conn.diagnostics().invalid_frames,1);assert.ok(!JSON.stringify(h.conn.diagnostics()).includes('synthetic'));h.conn.stop();
});
test('retry backs off on repeated open/close before the first valid snapshot',async()=>{
  const h=harness();await h.flush();h.sockets[0].open();h.sockets[0].onclose({code:1006});await h.advance(1000);
  h.sockets[1].open();h.sockets[1].onclose({code:1006});await h.advance(1999);assert.equal(h.sockets.length,2);
  await h.advance(1);assert.equal(h.sockets.length,3);assert.equal(h.conn.diagnostics().last_close_code,1006);h.conn.stop();
});
test('gift feedback includes all types and sums names by gift id; unchanged combos never animate twice',()=>{
  const before=[{gift_id:'1',gift_name:'花',quantity:99},{gift_id:'2',gift_name:'旧名',quantity:3}];
  const after=[{gift_id:'1',gift_name:'花',quantity:100},{gift_id:'2',gift_name:'新名',quantity:3},{gift_id:'3',gift_name:'车',quantity:5}];
  assert.deepEqual(giftQuantityChanges(before,after).map(r=>[r.id,r.quantity]),[['1',1],['3',5]]);
  assert.deepEqual(giftQuantityChanges(after,after),[]);
  assert.deepEqual(giftQuantityChanges([{gift_id:'2',quantity:7}],[{gift_id:'2',quantity:2},{gift_id:'2',quantity:5}]),[]);
  assert.deepEqual(giftQuantityChanges([],[{gift_id:'3',quantity:null},{gift_id:'4',quantity:-1}]),[]);
});

test('one desired detail subscription survives recovery and unsubscribes without another socket',async()=>{
  const h=harness();await h.flush();h.conn.subscribeDetail('a',true);
  h.sockets[0].open();assert.deepEqual(h.sockets[0].sent,[{type:'detail_subscription',streamer_id:'a',include_senders:true,compact:true}]);
  h.sockets[0].frame(full());h.sockets[0].onclose({code:1006});await h.advance(1000);
  h.sockets[1].open();assert.equal(h.sockets[1].sent[0].streamer_id,'a');
  h.conn.subscribeDetail(null);assert.equal(h.sockets[1].sent.at(-1).streamer_id,null);
  assert.equal(h.sockets.length,2);h.conn.stop();
});
test('unchanged row patches retain the list reference while independent metadata advances',async()=>{
  const h=harness();await h.flush();h.sockets[0].open();h.sockets[0].frame(full());
  const rows=h.data.at(-1).streamers;
  h.sockets[0].frame({type:'state_patch',seq:2,streamers:[],removed:[],meta:{server_time:123}});
  assert.equal(h.data.at(-1).streamers,rows);assert.equal(h.data.at(-1).server_time,123);h.conn.stop();
});

test('PK and gift detail subscriptions coexist and recover on the same socket',async()=>{
  const h=harness();await h.flush();h.conn.subscribeDetail('a');h.conn.subscribePK('a');h.sockets[0].open();
  assert.deepEqual(h.sockets[0].sent.map(x=>x.type),['detail_subscription','pk_subscription']);h.sockets[0].frame(full());
  h.sockets[0].frame({type:'state_patch',seq:2,streamers:[],removed:[],meta:{pk_detail:{streamer_id:'a'}}});
  assert.equal(h.data.at(-1).pk_detail.streamer_id,'a');h.sockets[0].onclose({code:1006});await h.advance(1000);h.sockets[1].open();
  assert.deepEqual(h.sockets[1].sent.map(x=>x.type),['detail_subscription','pk_subscription']);h.conn.subscribePK(null);
  assert.equal(h.sockets[1].sent.at(-1).streamer_id,null);assert.equal(h.sockets.length,2);h.conn.stop();
});
