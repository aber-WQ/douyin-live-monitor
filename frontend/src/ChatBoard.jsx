import React,{memo,useCallback,useEffect,useMemo,useRef,useState} from 'react';
import {clock,dateTime,number} from './formatting.mjs';
import {Icon} from './MonitorValues.jsx';
import {downloadFile} from './workflow.mjs';
import './chat-board.css';

const setCapture=(api,id,enabled)=>api('/api/streamers/'+id+'/chat-enabled','PATCH',{enabled});

export function ChatShortcut({row,busy,handler,api,notify}){
  const [saving,setSaving]=useState(false);
  const enabled=Boolean(row.chat_enabled);
  const hint=enabled?(row.enabled?'已开启':'已开启，普通监控暂停中'):'已关闭';
  async function toggle(){
    setSaving(true);
    try{
      await setCapture(api,row.id,!enabled);
      if(!enabled&&!row.enabled)notify(`${row.nickname}已开启弹幕开关，恢复普通监控后开始采集`);
      else if(enabled&&!row.enabled)notify(`${row.nickname}已关闭弹幕采集`);
    }catch(e){notify(e.message);}
    finally{setSaving(false);}
  }
  return <span className="chat-quick">
    <button type="button" className="chat-capture" role="switch" aria-checked={enabled}
      aria-label={`采集${row.nickname}的弹幕`} disabled={busy||saving} aria-busy={saving}
      title={`弹幕采集${hint} · 点击${enabled?'关闭':'开启'}，本机保留近 7 天公开弹幕、昵称、用户 ID、抖音号与等级`}
      onClick={toggle}><span/></button>
    <button type="button" className="chat-shortcut" aria-haspopup="dialog" disabled={saving}
      aria-label={`查看${row.nickname}的弹幕看板`} title={`查看弹幕看板 · 采集${hint}`}
      onClick={()=>handler.current.chat(row.id)}>弹幕<span>看板</span></button>
  </span>;
}

const CLUB_STATE_TEXT={0:'未加入',1:'已点亮',2:'已加入未点亮'};
const clubLevel=item=>{
  const state=item.club_state;
  if(state==null)return <span className="chat-unknown">未知</span>;
  if(state===0)return <span className="chat-unknown">未加入</span>;
  return <><strong>Lv.{item.club_level??'—'}</strong><small className="chat-state">{CLUB_STATE_TEXT[state]||'待确认'}</small></>;
};
const FrequencyTable=memo(function FrequencyTable({data,empty,showSpeakers,showPerson,person,detail,showDay,view}){
  if(!data?.items.length)return <div className="chat-empty"><Icon name="chat-square-text"/><span>{empty}</span></div>;
  const offset=(data.page-1)*data.page_size;
  const daily=view==='daily'&&!detail, persons=!person&&(view==='speakers'||view==='lookup'||detail);
  if(person)return <table className="chat-frequency chat-records">
    <thead><tr><th>序号</th><th>弹幕内容</th><th>发送次数</th><th>首次收到</th><th>最后收到 ↓</th></tr></thead>
    <tbody>{data.items.map((item,i)=><tr key={item.text}>
      <td>{offset+i+1}</td><td><bdi>{item.text}</bdi></td><td><strong>{number(item.count)}</strong></td>
      {[item.first_at,item.last_at].map((at,k)=><td key={k} title={dateTime(at)}>{dateTime(at).slice(5)}</td>)}
    </tr>)}</tbody></table>;
  const pct=(n,total)=>n!=null&&total?(n*100/total).toFixed(1)+'%':'—';
  const peakCount=Math.max(1,...data.items.map(item=>item.count||0));
  return <table className={`chat-frequency${persons?' is-persons':daily?' is-daily':''}`}>
    <thead><tr><th>{daily?'序号':'排名'}</th><th>{persons?'发言人 · 平台用户 ID':daily?'日期 · 当日热词':'弹幕内容'}</th>{!persons&&!daily&&<th className="chat-top-col">最高个人占比</th>}<th>次数{persons||view==='frequency'?' ↓':''}</th><th>最后收到</th>{!persons&&<th>已识别{view==='people'?' ↓':''}</th>}{persons&&<th className="chat-level-col" title="当前主播粉丝团灯牌等级与点亮状态">灯牌等级</th>}{persons&&<th className="chat-level-col" title="平台财富等级，仅供等级分析">财富等级</th>}</tr></thead>
    <tbody>{data.items.map((item,i)=><tr key={persons?item.id:item.text}>
      <td><span className={offset+i<3?'chat-top':''}>{offset+i+1}</span></td>
      <td><span className="chat-meter" style={{'--ratio':`${Math.min(100,Math.max(0,(item.count||0)/peakCount*100))}%`}}>{persons?<><button className="text-button chat-by-id" onClick={()=>showPerson(item)} title="查看此人在当前范围内的所有发言"><bdi>{item.nickname||'昵称未知'}</bdi> <span>查发言 ›</span></button><small className="chat-speaker-id">{item.id}</small>{item.display_id&&<small className="chat-speaker-id chat-display-id">抖音号 {item.display_id}</small>}</>:<><bdi>{item.text}</bdi>{daily&&<small className="chat-extra"> · {item.topic}（{number(item.topic_count)} 次）</small>}</>}</span></td>
      {!persons&&!daily&&<td className="chat-top-col" title="已识别的最高个人发送次数占这条弹幕全部出现次数的比例">{pct(item.top_count,item.count)}</td>}
      <td><span className="chat-count-cell"><strong>{number(item.count)}</strong><small className="chat-extra" title="占当前结果全部弹幕的比例">{pct(item.count,data.total)}</small></span></td>
      <td title={`首次收到 ${dateTime(item.first_at)} · 末次收到 ${dateTime(item.last_at)}`}>{showDay&&<small className="chat-last-day">{isoDay(Math.floor((item.last_at*1000+8*3600000)/dayMs)).slice(5)} </small>}{clock(item.last_at)}</td>
      {!persons&&<td>{daily?number(item.people)+" 人":<button className="text-button chat-people" onClick={()=>showSpeakers(item.text)}>{number(item.people)} 人<Icon name="chevron-right"/></button>}</td>}
      {persons&&<td className="chat-level-col">{clubLevel(item)}</td>}
      {persons&&<td className="chat-level-col">{item.wealth_level!=null?<strong>Lv.{item.wealth_level}</strong>:<span className="chat-unknown">—</span>}</td>}
    </tr>)}</tbody>
  </table>;
});

const dayMs=86400000;
const beijingDay=()=>Math.floor((Date.now()+8*3600000)/dayMs);
const isoDay=day=>new Date(day*dayMs).toISOString().slice(0,10);

function Board({row,rows,select,api,notify,onResume,expanded,setExpanded,lookup,onClose}){
  const [room,setRoom]=useState(lookup?.room||''),[page,setPage]=useState(1);
  const [view,setView]=useState(lookup?'lookup':'frequency');
  const [focus,setFocus]=useState(null);
  const [person,setPerson]=useState(()=>lookup?{...lookup,direct:true}:null);
  const finding=view==='lookup'&&!person;
  const showPerson=item=>{
    setPerson({...item,page,search,room:data.room_id||focus?.room,sessions,focus});
    setSearch('');setQuery('');setFocus(null);setPage(1);
  };
  function backToPeople(){
    if(person.direct){onClose();return;}
    setFocus(person.focus);setPage(person.page);setSearch(person.search);setQuery(person.search.trim());setPerson(null);
  }
  const [search,setSearch]=useState(''),[query,setQuery]=useState('');
  const [busy,setBusy]=useState(false),[refresh,setRefresh]=useState(0);
  const [result,setResult]=useState(null),[error,setError]=useState('');
  const [exporting,setExporting]=useState(false);
  const scroll=useRef(null);
  const liveRoom=row.stream_status==='live'&&row.enabled?row.room_id:null;
  const [mode,setMode]=useState(lookup?.mode||'session');
  const [today,setToday]=useState(beijingDay);
  const [day,setDay]=useState(lookup?.day??today);
  const [range,setRange]=useState(lookup?.range||[today-1,today]);
  useEffect(()=>{
    const timer=setTimeout(()=>{
      const next=beijingDay();
      setToday(next);setDay(next);setRange([next-1,next]);setPage(1);setFocus(null);setPerson(null);
    },(today+1)*dayMs-8*3600000-Date.now()+100);
    return()=>clearTimeout(timer);
  },[today]);
  const days=Array.from({length:7},(_,i)=>today-i);
  const dateMode=mode!=='session';
  const startDay=dateMode?isoDay(mode==='day'?day:range[0]):undefined;
  const endDay=dateMode?isoDay(mode==='day'?day:range[1]):undefined;
  const requested=dateMode?null:person?.room||focus?.room||room||liveRoom||null;
  function changeScope(){setPage(1);setFocus(null);setPerson(null);}
  function datePicker(label,value,change){
    return <label>{label}<select aria-label={label} value={value} onChange={e=>{changeScope();change(Number(e.target.value));}}>
      {days.map(d=><option key={d} value={d}>{isoDay(d)}{d===today?' · 今天':d===today-1?' · 昨天':''}</option>)}
    </select></label>;
  }
  const key=JSON.stringify([view,mode,today,startDay,endDay,requested,query,page,focus?.text,person?.id]);
  const data=result?.key===key?result.data:null;
  const sessions=person?.sessions||focus?.sessions||result?.data.sessions||[];
  const enabled=Boolean(data?.enabled??row.chat_enabled);
  const revision=`${row.chat_revision||0}:${row.chat_enabled}:${row.id}`;
  const latest=useRef(revision);
  latest.current=revision;
  const base='/api/streamers/'+row.id;
  const filters=useMemo(()=>({view:person?'lookup':view,speaker_id:person?.id,room_id:requested,start_day:startDay,end_day:endDay,query,speakers_for:focus?.text}),
    [view,requested,startDay,endDay,query,focus?.text,person?.id]);
  useEffect(()=>{
    const timer=setTimeout(()=>{if(search.trim()!==query){setQuery(search.trim());setPage(1);}},220);
    return()=>clearTimeout(timer);
  },[search,query]);
  useEffect(()=>{if(scroll.current)scroll.current.scrollTop=0;},[key]);
  useEffect(()=>{
    const controller=new AbortController();
    const atStart=latest.current;
    setError('');
    api(base+'/chat-board','POST',{...filters,page},{signal:controller.signal})
      .then(next=>{
        if(controller.signal.aborted)return;
        if(next.page&&next.page!==page){setPage(next.page);return;}
        if(page>1&&!next.items.length){setPage(Math.max(1,Math.ceil(next.matches/next.page_size)));return;}
        setResult({key,data:next,revision:atStart});
      }).catch(e=>{if(!controller.signal.aborted)setError(e.message);});
    return()=>controller.abort();
  },[api,base,key,filters,page,refresh]);

  // Subscribe to the existing row revision. No timer or platform query on an idle board.
  const dirty=Boolean(data&&result.revision!==revision&&(row.chat_enabled!==enabled||(dateMode?endDay===isoDay(today):!requested||requested===liveRoom)));
  useEffect(()=>{
    if(!dirty||error)return;
    const timer=setTimeout(()=>setRefresh(n=>n+1),data?.total>30000?10000:2500);
    return()=>clearTimeout(timer);
  },[dirty,result,error,data?.total]);
  async function toggle(){
    setBusy(true);
    try{
      await setCapture(api,row.id,!enabled);
      setFocus(null);setPerson(null);setRoom('');setPage(1);setRefresh(n=>n+1);
    }catch(e){notify(e.message);}
    finally{setBusy(false);}
  }
  async function exportBoard(){
    setExporting(true);
    const name=(row.nickname||'主播').replace(/[\\/:*?"<>|\x00-\x1f]/g,'_').slice(0,48);
    const period=dateMode?(startDay===endDay?startDay:startDay+'至'+endDay):'场次'+data.room_id;
    const label=person?'用户发言-'+person.id:finding?'查发言人':focus?'本条发言人':({frequency:'次数排行',people:'人数排行',speakers:'发言人榜',daily:'每日热词'})[view];
    try{
      const csv=await api(base+'/chat-board/export','POST',
        {...filters,room_id:dateMode?null:data.room_id},{asBlob:true});
      downloadFile(`弹幕-${name}-${period}-${label}.csv`,csv);
    }catch(e){notify(e.message);}
    finally{setExporting(false);}
  }
  const showSpeakers=useCallback(text=>{
    setFocus({text,page,room:data.room_id,sessions:data.sessions});setPage(1);
  },[data,page]);
  const pages=Math.max(1,Math.ceil((data?.matches||0)/(data?.page_size||50)));
  const selected=sessions.find(s=>s.room_id===data?.room_id);
  const status=!enabled?'已关闭':!row.enabled?'普通监控已暂停':row.stream_status==='offline'?'等待开播':
    !liveRoom?'等待在播确认':!['guest_ws','gift_ws'].includes(row.normal_source)?'等待消息连接':'已开启';
  const empty=error?'暂时无法读取榜单':!data?'正在读取…':focus?'这条弹幕暂无可确认的发言人。':person&&!query?'此范围内没有采集到该用户的公开弹幕。':query?(finding?'没有匹配的发言人':'没有匹配的弹幕'):
    dateMode?'所选日期没有采集到公开文字弹幕。':!enabled?'打开「采集弹幕」后，从新收到的公开弹幕开始统计。':
    row.enabled?'该场次还没有收到可统计的公开文字弹幕。':'恢复普通监控后继续采集。';
  return <>
    <div className="chat-controls">
    <div className="chat-selectors">
      <label>主播<select aria-label="弹幕主播" value={row.id} onChange={e=>select(e.target.value)}>
        {rows.map(r=><option value={r.id} key={r.id}>{r.nickname}{r.chat_enabled?' · 开启':''}</option>)}
      </select></label>
      <label className="chat-switch"><input type="checkbox" checked={enabled} aria-label="采集弹幕" disabled={busy||!data} onChange={toggle}/>采集弹幕</label>
      <span className={'chat-status'+(status==='已开启'?' enabled':status==='普通监控已暂停'?' paused':'')}>{status}</span>
      {!row.enabled&&enabled&&onResume&&<button type="button" className="text-button chat-resume" onClick={()=>onResume(row)}>恢复监控</button>}
      <div className="chat-actions">
        <button type="button" className="button secondary" aria-pressed={expanded} onClick={()=>setExpanded(!expanded)}>
          <Icon name={expanded?'arrows-angle-contract':'arrows-angle-expand'}/>{expanded?'还原':'放大'}
        </button>
        <button type="button" className="button primary" title="导出当前条件的全部匹配结果，包含所有页"
          disabled={exporting||!data?.matches||!!error||search.trim()!==query} onClick={exportBoard}>
          <Icon name="download"/>{exporting?'正在导出…':'导出 CSV'}
        </button>
      </div>
    </div>
    <div className="chat-scope">
      <div role="group" aria-label="统计方式">
        {[['session','按场次'],['day','按日期'],['range','自定义日期']].map(([id,title])=>
          <button key={id} type="button" aria-pressed={mode===id} onClick={()=>{if(id!==mode){changeScope();setMode(id);}}}>{title}</button>)}
      </div>
      {mode==='session'?<label>场次<select aria-label="弹幕场次" value={person?.room||focus?.room||room} onChange={e=>{changeScope();setRoom(e.target.value);setPage(1);}}>
        <option value="">{liveRoom?'本场 · 跟随直播':'最近有记录的场次'}</option>
        {person?.direct&&room&&!sessions.some(s=>s.room_id===room)&&<option value={room}>指定场次 · {room}</option>}
        {sessions.map(s=><option key={s.room_id} value={s.room_id}>{dateTime(s.first_at)} 起{liveRoom===s.room_id?' · 本场':''}</option>)}
      </select></label>:mode==='day'?datePicker('日期',day,setDay):<>
        {datePicker('开始日期',range[0],v=>setRange([v,Math.max(v,range[1])]))}
        {datePicker('结束日期',range[1],v=>setRange([Math.min(v,range[0]),v]))}
      </>}
    </div>
    </div>
    {!focus&&!person&&<div className="insight-bar">
      <div className="segments">{[['frequency','次数排行'],['people','人数排行'],['speakers','发言人榜'],['lookup','查用户发言'],['daily','每日热词']].map(([id,label])=>
        <button key={id} aria-pressed={view===id} onClick={()=>{if((id==='lookup')!==finding){setSearch('');setQuery('');}setView(id);setPage(1);}}>{label}</button>)}</div>
      <span title="按已识别平台 ID 去重，未知身份不计入人数">发言 {number(data?.participants)} 人</span>
      <span title="仅计算已识别身份的消息">人均 {data?.participants?((data.total-data.unidentified)/data.participants).toFixed(1):'—'} 条</span>
      <span title="去除每种内容的第一次后，剩余次数占比">重复 {data?.total?((1-data.distinct_count/data.total)*100).toFixed(1)+'%':'—'}</span>
      {data?.repeat_speakers!=null&&data.participants>0&&<>
        <span title="在当前范围内至少发言两次的已识别用户">多次发言 {number(data.repeat_speakers)} 人</span>
        <span title="当前筛选中，发送次数最多的前十位发言人占全部已识别发言的比例">前十占比 {(100*data.top_ten_messages/(data.total-data.unidentified)).toFixed(1)}%</span>
      </>}
      {data?.rooms>1&&<span title="至少两场发送过当前筛选内容的同一平台 ID">跨场 {number(data.returning)} 人</span>}
      {!!data?.unidentified&&<span>未识别 {number(data.unidentified)} 条</span>}
    </div>}
    {person?<div className="chat-totals chat-person">
      <button className="button secondary" onClick={backToPeople}>‹ 返回</button>
      <bdi>{person.nickname||'昵称未知'}</bdi><span>ID {person.id}</span>
      <span>{query?'匹配':'累计'} <strong>{number(data?.total)}</strong> 条 · {number(data?.distinct_count)} 种</span>
      <input type="search" aria-label="筛选该用户发言" placeholder="筛选该用户发言" value={search} onChange={e=>setSearch(e.target.value)} maxLength={128}/>
    </div>:focus?<div className="chat-totals chat-focus">
      <button className="button secondary" onClick={()=>{setPage(focus.page);setFocus(null);}}>‹ 返回排行</button>
      <bdi title={focus.text}>{focus.text}</bdi>
      <span>共 <strong>{number(data?.total)}</strong> 条</span>
      <span>已识别 <strong>{number(data?.matches)}</strong> 人</span>
      {!!data?.unidentified&&<span>{number(data.unidentified)} 条身份未确认</span>}
    </div>:<div className="chat-totals">
      <span>{query?'匹配':'已收到'} <strong>{number(data?.total)}</strong> 条</span>
      <span>不同内容 <strong>{number(data?.distinct_count)}</strong> 种</span>
      <span className="chat-time">{!data?(error?'读取失败':'正在读取…'):dateMode?'北京时间 · '+sessions.length+' 场有记录':selected?`首条 ${dateTime(selected.first_at)} · 末条 ${dateTime(selected.last_at)}`:'暂无记录'}</span>
      <input type="search" aria-label={finding?'搜索发言人':'搜索弹幕'} placeholder={finding?'昵称 / 抖音号 / 平台 ID':'搜索弹幕内容'} value={search} onChange={e=>setSearch(e.target.value)} maxLength={128}/>
    </div>}
    {error&&<p className="error" role="alert">{error}{data?' · 显示上次读取结果':''} <button className="text-button" onClick={()=>setRefresh(n=>n+1)}>重试</button></p>}
    {!!data?.skipped&&<p className="error">本次运行有 {number(data.skipped)} 条弹幕超出处理限制，未计入榜单。</p>}
    <div className="chat-scroll" tabIndex={0} ref={scroll} aria-label="弹幕出现次数排行">
      <FrequencyTable view={view} data={data} empty={empty} detail={!!focus} showDay={mode==='range'} showSpeakers={showSpeakers} person={person} showPerson={showPerson}/>
    </div>
    <footer className="chat-footer">
      <div>{person?'相同内容合并，按末次收到时间倒序。仅保留首末时间，不还原中间时刻。':finding?'输入昵称、抖音号或平台 ID，点击发言人查看所选范围内的全部发言。':focus||view==='speakers'?'按平台 ID 区分同名用户，点击昵称查看此人的发言。':'点击人数查看发言人，按正文搜索可筛选排行。'}<br/>仅统计近 7 天已采集的公开弹幕。身份未知不归入个人，导出文件请妥善保管。</div>
            <div className="chat-pager">
        <span>{!focus&&query?'匹配 ':''}{number(data?.matches)} {person?'种':focus||finding||view==='speakers'?'人':view==='daily'?'天':'种'}</span>
        <button className="button secondary" disabled={page<=1||!data} onClick={()=>setPage(page-1)}>上一页</button>
        {page} / {pages}
        <button className="button secondary" disabled={page>=pages||!data} onClick={()=>setPage(page+1)}>下一页</button>
      </div>
    </footer>
  </>;
}

export function ChatBoard({Modal,rows,initialId,lookup,api,notify,onResume,onClose}){
  const [expanded,setExpanded]=useState(false);
  const [selected,setSelected]=useState(()=>initialId||rows.find(r=>r.chat_enabled&&r.stream_status==='live')?.id||
    rows.find(r=>r.chat_enabled)?.id||rows.find(r=>r.stream_status==='live')?.id||rows[0]?.id);
  const row=rows.find(r=>r.id===selected)||rows[0];
  return <Modal title="弹幕看板" icon="chat-square-text" className={expanded?'chat-board chat-expanded':'chat-board'} closeText onClose={onClose}>
    {row?<Board key={row.id} lookup={initialId===row.id?lookup:null} {...{row,rows,api,notify,onResume,expanded,setExpanded,onClose}} select={setSelected}/>:<p>请先在监控列表添加主播。</p>}
  </Modal>;
}
