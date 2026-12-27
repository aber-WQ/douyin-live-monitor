import React,{memo,useCallback,useEffect,useMemo,useRef,useState} from 'react';
import {clock,dateTime,number} from './formatting.mjs';
import {Icon} from './MonitorValues.jsx';
import {downloadFile} from './workflow.mjs';
import './entry-board.css';

const setCapture=(api,id,enabled)=>api('/api/streamers/'+id+'/entry-enabled','PATCH',{enabled});
const STATE_TEXT={0:'无灯牌',1:'已点亮',2:'已加入未点亮'};
const dayMs=86400000;
const beijingDay=()=>Math.floor((Date.now()+8*3600000)/dayMs);
const isoDay=day=>new Date(day*dayMs).toISOString().slice(0,10);

export function EntryShortcut({row,busy,handler,api,notify}){
  const [saving,setSaving]=useState(false);
  const enabled=Boolean(row.entry_enabled);
  const hint=enabled?(row.enabled?'已开启':'已开启，普通监控暂停中'):'已关闭';
  async function toggle(){
    setSaving(true);
    try{
      await setCapture(api,row.id,!enabled);
      if(!enabled&&!row.enabled)notify(`${row.nickname}已开启进场开关，恢复普通监控后开始采集`);
      else if(enabled&&!row.enabled)notify(`${row.nickname}已关闭进场采集`);
    }catch(e){notify(e.message);}
    finally{setSaving(false);}
  }
  return <span className="chat-quick">
    <button type="button" className="chat-capture entry-capture" role="switch" aria-checked={enabled}
      aria-label={`采集${row.nickname}的进场用户`} disabled={busy||saving} aria-busy={saving}
      title={`进场采集${hint} · 点击${enabled?'关闭':'开启'}，本机保留近 7 天昵称、用户 ID、抖音号与等级`}
      onClick={toggle}><span/></button>
    <button type="button" className="chat-shortcut" aria-haspopup="dialog" disabled={saving}
      aria-label={`查看${row.nickname}的进场分析`} title={`查看进场分析 · 采集${hint}`}
      onClick={()=>handler.current.entry(row.id)}>进场<span>分析</span></button>
  </span>;
}

const ClubLevel=({item})=>{
  if(item.club_state==null)return <span className="unknown">未知</span>;
  if(item.club_state===0)return <span className="unknown">—</span>;
  return <span className="lv">Lv.{item.club_level??'—'}</span>;
};

const PeopleTable=memo(function PeopleTable({data,empty,onLookup,showDate}){
  if(!data?.items.length)return <div className="chat-empty"><Icon name="people"/><span>{empty}</span></div>;
  const offset=(data.page-1)*data.page_size;
  const when=stamp=><td title={dateTime(stamp)}>{showDate&&<small className="sub">{isoDay(Math.floor((stamp*1000+8*3600000)/dayMs)).slice(5)} </small>}{clock(stamp)}</td>;
  return <table className="entry-table">
    <thead><tr>
      <th>序号</th><th>进场用户 · 平台用户 ID</th><th>进场次数</th><th>灯牌等级</th><th>点亮状态</th>
      <th>财富等级</th><th>首次进场</th><th>末次进场</th><th className="entry-body-col">最近弹幕正文</th>
    </tr></thead>
    <tbody>{data.items.map((item,i)=><tr key={item.id}>
      <td>{offset+i+1}</td>
      <td><button type="button" className="text-button entry-lookup" title="按平台 ID 查询此人在当前范围的弹幕" onClick={()=>onLookup(item)}><bdi>{item.nickname||'昵称未知'}</bdi> <small>查发言 ›</small></button>
        <span className="sub">uid {item.id}</span>
        {item.display_id&&<span className="sub dy">抖音号 {item.display_id}</span>}</td>
      <td>{number(item.times)}</td>
      <td className="entry-level-col"><ClubLevel item={item}/></td>
      <td><span className={'pill '+(item.club_state===1?'lit':item.club_state===2?'unlit':'none')}>
        {STATE_TEXT[item.club_state]||'未知'}</span></td>
      <td className="entry-level-col">{item.wealth_level!=null?<span className="lv">Lv.{item.wealth_level}</span>:<span className="unknown">—</span>}</td>
      {when(item.first_at)}{when(item.last_at)}
      <td className="entry-body-col" title={item.body||''} onClick={e=>e.currentTarget.classList.toggle('expanded')}>
        {item.body||'—'}</td>
    </tr>)}</tbody>
  </table>;
});

function clubBars(club){
  const max=Math.max(1,...club.map(d=>d.n));
  return club.map(d=>{
    const w=Math.max(1,Math.round(d.n/max*100));
    const litpct=Math.round(d.lit/d.n*100);
    return <div key={d.level} className={`entry-hrow${d.n===max?' max':''}${d.level>=16?' focus':''}`}
      title={`${d.level} 级：共 ${number(d.n)} 人（已点亮 ${number(d.lit)} / 已加入未点亮 ${number(d.n-d.lit)}）`}>
      <span className="entry-hlv"><b>{d.level}</b> 级</span>
      <span className="entry-htrack"><span className="entry-hfill" style={{'--w':`${w}%`}}>
        <span className="entry-lit" style={{'--litpct':`${litpct}%`}}/>
        <span className="entry-unlit"/>
      </span></span>
      <span className="entry-hnum">{number(d.n)}</span>
    </div>;
  });
}

function wealthBars(wealth){
  const max=Math.max(1,...wealth.map(d=>d.n));
  return wealth.map(d=><div key={d.label} className={`entry-wbar${d.n===max?' max':''}${d.n===0?' zero':''}`}>
    <span className="entry-wnum">{d.n?number(d.n):''}</span>
    <span className="entry-wstack" style={{'--h':`${Math.max(2,Math.round(d.n/max*100))}%`}}/>
    <span className="entry-wtick">{d.label}</span>
  </div>);
}

function exportImage(data,name,period){
  const club=data.club||[],wealth=data.wealth||[];
  const canvas=document.createElement('canvas');
  canvas.width=1400;canvas.height=Math.max(760,260+club.length*24+480);
  const g=canvas.getContext('2d');
  g.fillStyle='#ffffff';g.fillRect(0,0,canvas.width,canvas.height);
  g.fillStyle='#122442';g.font='bold 22px "Microsoft YaHei",sans-serif';
  g.fillText(`进场用户等级分析 · ${name}`,40,46);
  g.fillStyle='#586c86';g.font='13px "Microsoft YaHei",sans-serif';
  g.fillText(`按平台用户 ID 去重 · ${period} · 观测 ${number(data.total)} 条 / 去重 ${number(data.people)} 人`,40,72);
  let y=110;
  g.fillStyle='#122442';g.font='bold 16px "Microsoft YaHei",sans-serif';
  g.fillText('灯牌等级分布（逐档人数 · 已点亮 / 已加入未点亮）',40,y);y+=22;
  const cMax=Math.max(1,...club.map(d=>d.n));
  g.font='13px "Microsoft YaHei",sans-serif';
  for(const d of club){
    const x=260,w=Math.max(2,Math.round(d.n/cMax*900));
    const lit=Math.round(d.lit/d.n*w);
    g.fillStyle='#586c86';g.fillText(`${d.level} 级`,40,y+13);
    g.fillStyle='#f7f9fc';g.fillRect(x,y,900,15);
    g.fillStyle='#285beb';g.fillRect(x,y,lit,15);
    g.fillStyle='#a9bde8';g.fillRect(x+lit,y,w-lit,15);
    g.fillStyle='#314764';g.fillText(number(d.n),1180,y+13);
    y+=24;
  }
  y+=34;
  g.fillStyle='#122442';g.font='bold 16px "Microsoft YaHei",sans-serif';
  g.fillText('财富等级分桶',40,y);y+=20;
  const wMax=Math.max(1,...wealth.map(d=>d.n));
  const bw=150,gap=30;
  g.font='13px "Microsoft YaHei",sans-serif';
  wealth.forEach((d,i)=>{
    const x=40+i*(bw+gap),h=Math.max(2,Math.round(d.n/wMax*180));
    g.fillStyle='#285beb';g.fillRect(x,y+180-h,bw,h);
    g.fillStyle='#314764';g.fillText(number(d.n),x,y+180-h-8);
    g.fillStyle='#586c86';g.fillText(d.label,x,y+202);
  });
  y+=240;
  g.fillStyle='#586c86';g.font='12px "Microsoft YaHei",sans-serif';
  g.fillText('平台抽样观测样本，不代表全部进场观众或场观 UV/PV；等级仅供分析，不作消费凭证。',40,y);
  canvas.toBlob(blob=>{if(blob)downloadFile(`进场分析-${name}-${period}.png`,blob);},'image/png');
}

function Board({row,rows,select,api,notify,lookup,onResume,expanded,setExpanded,showBody,setShowBody}){
  const [charts,setCharts]=useState(true);
  const [clubState,setClubState]=useState(''),[clubLevel,setClubLevel]=useState(''),[wealth,setWealth]=useState('');
  const narrow=(set,value)=>{set(value);setPage(1);};
  const hasFilters=clubLevel||clubState||wealth;
  const [room,setRoom]=useState(''),[page,setPage]=useState(1);
  const [search,setSearch]=useState(''),[query,setQuery]=useState('');
  const [busy,setBusy]=useState(false),[refresh,setRefresh]=useState(0);
  const [result,setResult]=useState(null),[error,setError]=useState('');
  const [exporting,setExporting]=useState(false);
  const scroll=useRef(null);
  const liveRoom=row.stream_status==='live'&&row.enabled?row.room_id:null;
  const [mode,setMode]=useState('session');
  const [today,setToday]=useState(beijingDay);
  const [day,setDay]=useState(today);
  const [range,setRange]=useState([today-1,today]);
  useEffect(()=>{
    const timer=setTimeout(()=>{
      const next=beijingDay();setToday(next);setDay(next);setRange([next-1,next]);setPage(1);
    },(today+1)*dayMs-8*3600000-Date.now()+100);
    return()=>clearTimeout(timer);
  },[today]);
  const days=Array.from({length:7},(_,i)=>today-i);
  const dateMode=mode!=='session';
  const startDay=dateMode?isoDay(mode==='day'?day:range[0]):undefined;
  const endDay=dateMode?isoDay(mode==='day'?day:range[1]):undefined;
  const requested=dateMode?null:room||liveRoom||null;
  function changeScope(){setPage(1);}
  function datePicker(label,value,change){
    return <label>{label}<select aria-label={label} value={value} onChange={e=>{changeScope();change(Number(e.target.value));}}>
      {days.map(d=><option key={d} value={d}>{isoDay(d)}{d===today?' · 今天':d===today-1?' · 昨天':''}</option>)}
    </select></label>;
  }
  const key=JSON.stringify([mode,today,startDay,endDay,requested,query,page,clubLevel,clubState,wealth,showBody]);
  const data=result?.key===key?result.data:null;
  const sessions=result?.data.sessions||[];
  const enabled=Boolean(data?.enabled??row.entry_enabled);
  const revision=`${row.entry_revision||0}:${row.entry_enabled}:${showBody?row.chat_revision||0:0}:${row.id}`;
  const latest=useRef(revision);latest.current=revision;
  const base='/api/streamers/'+row.id;
  const filters=useMemo(()=>({room_id:requested,start_day:startDay,end_day:endDay,query,club_level:clubLevel?Number(clubLevel):undefined,club_state:clubState||undefined,wealth:wealth||undefined,include_bodies:showBody}),
    [requested,startDay,endDay,query,clubLevel,clubState,wealth,showBody]);
  useEffect(()=>{
    const timer=setTimeout(()=>{if(search.trim()!==query){setQuery(search.trim());setPage(1);}},220);
    return()=>clearTimeout(timer);
  },[search,query]);
  useEffect(()=>{if(scroll.current)scroll.current.scrollTop=0;},[key]);
  useEffect(()=>{
    const controller=new AbortController();
    const atStart=latest.current;
    setError('');
    api(base+'/entry-board','POST',{...filters,page},{signal:controller.signal})
      .then(next=>{
        if(controller.signal.aborted)return;
        if(next.page&&next.page!==page){setPage(next.page);return;}
        if(page>1&&!next.items.length){setPage(Math.max(1,Math.ceil(next.matches/next.page_size)));return;}
        setResult({key,data:next,revision:atStart});
      }).catch(e=>{if(!controller.signal.aborted)setError(e.message);});
    return()=>controller.abort();
  },[api,base,key,filters,page,refresh]);
  const lookupPerson=useCallback(item=>{
    lookup(row.id,{id:item.id,nickname:item.nickname,mode,room:data.room_id,day,range});
  },[lookup,row.id,mode,data?.room_id,day,range]);
  const dirty=Boolean(data&&result.revision!==revision&&(row.entry_enabled!==enabled||(dateMode?endDay===isoDay(today):!requested||requested===liveRoom)));
  useEffect(()=>{
    if(!dirty||error)return;
    const timer=setTimeout(()=>setRefresh(n=>n+1),data?.people>30000?10000:2500);
    return()=>clearTimeout(timer);
  },[dirty,result,error,data?.people]);
  async function toggle(){
    setBusy(true);
    try{await setCapture(api,row.id,!enabled);setRoom('');setPage(1);setRefresh(n=>n+1);}
    catch(e){notify(e.message);}
    finally{setBusy(false);}
  }
  const name=(row.nickname||'主播').replace(/[\\/:*?"<>|\x00-\x1f]/g,'_').slice(0,48);
  const period=dateMode?(startDay===endDay?startDay:startDay+'至'+endDay):'场次'+(data?.room_id||'');
  async function exportBoard(){
    setExporting(true);
    try{
      const csv=await api(base+'/entry-board/export','POST',
        {...filters,room_id:dateMode?null:data.room_id},{asBlob:true});
      downloadFile(`进场分析-${name}-${period}-用户明细.csv`,csv);
    }catch(e){notify(e.message);}
    finally{setExporting(false);}
  }
  const pages=Math.max(1,Math.ceil((data?.matches||0)/(data?.page_size||50)));
  const selected=sessions.find(s=>s.room_id===data?.room_id);
  const status=!enabled?'已关闭':!row.enabled?'普通监控已暂停':row.stream_status==='offline'?'等待开播':
    !liveRoom?'等待在播确认':!['guest_ws','gift_ws'].includes(row.normal_source)?'等待消息连接':'已开启';
  const empty=error?'暂时无法读取看板':!data?'正在读取…':query?'没有匹配的进场用户':
    dateMode?'所选日期没有采集到进场用户。':!enabled?'打开「采集进场用户」后，从新收到的进场消息开始统计。':
    row.enabled?'该场次还没有收到可统计的进场消息。':'恢复普通监控后继续采集。';
  const states=data?.states||{};
  const hasLamp=data?states.lit+states.unlit:null;
  const toggleBody=useCallback(()=>setShowBody(v=>!v),[]);
  return <>
    <div className="chat-controls">
      <div className="chat-selectors">
        <label>主播<select aria-label="进场分析主播" value={row.id} onChange={e=>select(e.target.value)}>
          {rows.map(r=><option value={r.id} key={r.id}>{r.nickname}{r.entry_enabled?' · 开启':''}</option>)}
        </select></label>
        <label className="chat-switch"><input type="checkbox" checked={enabled} aria-label="采集进场用户" disabled={busy||!data} onChange={toggle}/>采集进场用户</label>
        <span className={'chat-status'+(status==='已开启'?' enabled':status==='普通监控已暂停'?' paused':'')}>{status}</span>
        {!row.enabled&&enabled&&onResume&&<button type="button" className="text-button chat-resume" onClick={()=>onResume(row)}>恢复监控</button>}
        <div className="chat-actions">
          <button type="button" className="button secondary" aria-pressed={expanded} onClick={()=>setExpanded(!expanded)}>
            <Icon name={expanded?'arrows-angle-contract':'arrows-angle-expand'}/>{expanded?'还原':'放大'}</button>
          <button type="button" className="button secondary" aria-pressed={showBody} onClick={toggleBody}
            title="正文只存在于弹幕路，进场消息本身没有正文">显示正文</button>
          <button type="button" className="button secondary" disabled={!data?.people}
            onClick={()=>exportImage(data,name,period)}><Icon name="image"/>导出图片</button>
          <button type="button" className="button primary" title="导出当前条件的全部匹配页"
            disabled={exporting||!data?.matches||!!error||search.trim()!==query} onClick={exportBoard}>
            <Icon name="download"/>{exporting?'正在导出…':'导出 CSV'}</button>
        </div>
      </div>
      <div className="chat-scope">
        <div className="segments" role="group" aria-label="统计方式">
          {[['session','按场次'],['day','按日期'],['range','自定义日期']].map(([id,title])=>
            <button key={id} type="button" aria-pressed={mode===id} onClick={()=>{if(id!==mode){changeScope();setMode(id);}}}>{title}</button>)}
        </div>
        {mode==='session'?<label>场次<select aria-label="进场场次" value={room} onChange={e=>{setRoom(e.target.value);setPage(1);}}>
          <option value="">{liveRoom?'本场 · 跟随直播':'最近有记录的场次'}</option>
          {sessions.map(s=><option key={s.room_id} value={s.room_id}>{dateTime(s.first_at)} 起{liveRoom===s.room_id?' · 本场':''}</option>)}
        </select></label>:mode==='day'?datePicker('日期',day,setDay):<>
          {datePicker('开始日期',range[0],v=>setRange([v,Math.max(v,range[1])]))}
          {datePicker('结束日期',range[1],v=>setRange([Math.min(v,range[0]),v]))}
        </>}
        <span className="chat-status">{!data?(error?'读取失败':'正在读取…'):dateMode?`北京时间 · ${sessions.length} 场有记录`:selected?`首条 ${dateTime(selected.first_at)} · 末条 ${dateTime(selected.last_at)}`:'暂无记录'}</span>
      </div>
    </div>
    <div className="insight-bar entry-summary">
      <div className="stat"><b>{number(data?.total)}</b>已识别进场次数</div>
      <div className="stat"><b>{number(data?.people)}</b>去重人数 <small>按 ID</small></div>
      <div className="stat"><b>{number(hasLamp)}</b>有灯牌 <small>{data?.people?(hasLamp*100/data.people).toFixed(1)+'%':'—'}</small></div>
      <div className="stat"><b>{number(states.none)}</b>无灯牌</div>
      <div className="stat"><b>{number(states.unlit)}</b>已加入未点亮</div>
      <div className="stat"><b>{number(states.unknown)}</b>灯牌未知</div>
      <button className="text-button" aria-expanded={charts} onClick={()=>setCharts(!charts)}>{charts?'收起分布图':'展开分布图'}</button>
      {charts&&<div className="legend"><span><i style={{background:'var(--lit)'}}></i>已点亮</span>
        <span><i style={{background:'var(--unlit)'}}></i>已加入未点亮</span>
        <span><i style={{background:'var(--none)'}}></i>无灯牌</span></div>}
    </div>
    <div className="entry-charts" hidden={!charts} style={!charts?{display:'none'}:undefined}>
      <div className="entry-panel">
        <h2>灯牌等级分布 <small>全部已识别用户 · 条内按点亮状态堆叠</small><span className="unit">单位：人（去重）</span></h2>
        <div className="entry-hbar-head"><span>等级</span><span>人数条形（相对最高档）· 悬停看拆分</span><span>该档人数</span></div>
        <div className="entry-hbars">{clubBars(data?.club||[])}</div>
        <div className="entry-state-cards">
          <div className="entry-state-card"><div className="k"><i style={{background:'var(--lit)'}}></i>已点亮</div>
            <div className="v">{number(states.lit)}</div><div className="p">占有灯牌 {hasLamp?(states.lit*100/hasLamp).toFixed(1)+'%':'—'}</div></div>
          <div className="entry-state-card"><div className="k"><i style={{background:'var(--unlit)'}}></i>已加入未点亮</div>
            <div className="v">{number(states.unlit)}</div><div className="p">占有灯牌 {hasLamp?(states.unlit*100/hasLamp).toFixed(1)+'%':'—'}</div></div>
          <div className="entry-state-card"><div className="k"><i style={{background:'var(--none)'}}></i>无灯牌 / 未加入</div>
            <div className="v">{number(states.none)}</div><div className="p">占去重 {data?.people?(states.none*100/data.people).toFixed(1)+'%':'—'}</div></div>
        </div>
        <div className="entry-foot">按观测用户去重，悬停查看该等级的点亮分布。</div>
      </div>
      <div className="entry-panel">
        <h2>财富等级分桶 <small>平台下发等级整数</small><span className="unit">单位：人（去重）</span></h2>
        <div className="entry-wealth-bars">{wealthBars(data?.wealth||[])}</div>
        <div className="entry-state-cards" style={{gridTemplateColumns:'repeat(2,1fr)'}}>
          <div className="entry-state-card"><div className="k">未知 / 未下发</div><div className="v">{number(data?.wealth_unknown)}</div><div className="p">不并入任何桶</div></div>
          <div className="entry-state-card"><div className="k">75 级以上</div><div className="v">{number(data?.wealth_over)}</div><div className="p">单独统计</div></div>
        </div>
        <div className="entry-foot">按人数统计。等级无法证明实际消费。</div>
      </div>
    </div>
    <div className="entry-table-head">
      <span className="matched">匹配 {number(data?.matches)} 人</span>
      <select aria-label="灯牌状态筛选" value={clubState} onChange={e=>narrow(setClubState,e.target.value)}>
        <option value="">全部状态</option><option value="lit">已点亮</option><option value="unlit">未点亮</option><option value="none">未加入</option><option value="unknown">未知</option>
      </select>
      <select aria-label="灯牌等级筛选" value={clubLevel} onChange={e=>narrow(setClubLevel,e.target.value)}>
        <option value="">全部灯牌等级</option>{Array.from(new Set([...Array.from({length:20},(_,i)=>i+1),...(data?.club||[]).map(d=>d.level),...(clubLevel?[Number(clubLevel)]:[])])).map(n=><option key={n} value={n}>{n} 级</option>)}
      </select>
      <select aria-label="财富等级筛选" value={wealth} onChange={e=>narrow(setWealth,e.target.value)}>
        <option value="">全部财富等级</option>{['≤30','31-40','41-50','51-60','61-70','71-75'].map(v=><option key={v} value={v}>{v} 级</option>)}<option value="over">75 级以上</option><option value="unknown">未知</option>
      </select>
      {hasFilters&&<button className="text-button" onClick={()=>{setPage(1);setWealth('');setClubLevel('');setClubState('');}}>清除等级筛选</button>}
      <input type="search" placeholder="搜索昵称 / 抖音号 / 平台 ID" aria-label="搜索进场用户"
        value={search} onChange={e=>setSearch(e.target.value)} maxLength={128}/>
    </div>
    {error&&<p className="error" role="alert">{error}{data?' · 显示上次读取结果':''} <button className="text-button" onClick={()=>setRefresh(n=>n+1)}>重试</button></p>}
    {!!data?.skipped&&<p className="error">本次运行有 {number(data.skipped)} 条进场消息超出处理限制，未计入看板。</p>}
    <div className="entry-scroll" tabIndex={0} ref={scroll} aria-label="进场用户明细">
      <PeopleTable showDate={mode==='range'&&startDay!==endDay} data={data} empty={empty} onLookup={lookupPerson}/>
    </div>
    <footer className="chat-footer">
      <div>分布图按全部已识别用户去重。筛选仅影响明细与 CSV。进场观测不代表全量观众。<br/>本机保留近 7 天记录。最近弹幕取自已保存的弹幕，开启弹幕采集后才有记录。</div>
      <div className="chat-pager">
        <span>{number(data?.matches)} 人</span>
        <button className="button secondary" disabled={page<=1||!data} onClick={()=>setPage(page-1)}>上一页</button>
        {page} / {pages}
        <button className="button secondary" disabled={page>=pages||!data} onClick={()=>setPage(page+1)}>下一页</button>
      </div>
    </footer>
  </>;
}

export function EntryBoard({Modal,rows,initialId,api,notify,lookup,onResume,onClose}){
  const [expanded,setExpanded]=useState(false);
  const [showBody,setShowBody]=useState(false);
  const [selected,setSelected]=useState(()=>initialId||rows.find(r=>r.entry_enabled&&r.stream_status==='live')?.id||
    rows.find(r=>r.entry_enabled)?.id||rows.find(r=>r.stream_status==='live')?.id||rows[0]?.id);
  const row=rows.find(r=>r.id===selected)||rows[0];
  return <Modal title="进场用户等级分析" icon="people" className={`entry-board${expanded?' entry-expanded':''}${showBody?' show-body':''}`} closeText onClose={onClose}>
    {row?<Board key={row.id} {...{row,rows,api,notify,lookup,onResume,expanded,setExpanded,showBody,setShowBody}} select={setSelected}/>:<p>请先在监控列表添加主播。</p>}
  </Modal>;
}

const PROFILE_COLUMNS = [
  ['平台用户 ID','uid'],['昵称','nickname'],['抖音号','display_id'],['灯牌等级','club_level'],
  ['灯牌状态','club_state'],['财富等级','wealth_level'],['开放编号','sec_uid'],['短号','short_id'],
  ['性别','gender'],['签名','signature'],['用户等级','user_level'],['经验值','experience'],
  ['城市','city'],['认证标识','verified'],['关注数','following_count'],['粉丝数','follower_count'],
  ['粉丝票数量','fan_ticket_count'],['年龄区间','age_range'],['头像','avatar_thumb'],
  ['粉丝团名称','club_name'],['粉丝团徽章','club_badge'],['其他主播灯牌','prefer_club'],
  ['财富等级名称','wealth_name'],['总钻石数','wealth_total_diamond'],['当前钻石数','wealth_now_diamond'],
  ['本级下限','wealth_min_diamond'],['本级上限','wealth_max_diamond'],
  ['升级所需','wealth_upgrade_need'],['财富得分','wealth_score'],['开放 ID','open_id'],
];
const EVENT_COLUMNS = [['用户 · 平台 ID','identity'],['事件类型','kind'],
  ['事件明细','detail'],['次数','times'],['首次观测','first_at'],['末次观测','last_at']];
const CORE_PROFILE_COLUMNS=[['用户 · 平台 ID','identity'],['抖音号','display_id'],['灯牌','club_level'],['状态','club_state'],['财富','wealth_level'],['城市','city'],['粉丝数','follower_count'],['观测次数','times'],['最近观测','last_at']];
const profileValue=(item,key)=>{
  const v=item[key];
  if(key==='club_state')return STATE_TEXT[v]??'未知';
  if(key==='kind')return KIND_TEXT[v]||v;
  if(key==='first_at'||key==='last_at')return v?dateTime(v):'—';
  if(v==null||v==='')return '—';
  if(key==='verified')return v?'已认证':'未认证';
  if(['club_level','wealth_level','user_level'].includes(key))return 'Lv.'+v;
  return typeof v==='number'?number(v):String(v);
};

const engagementLabels={entry:'进场',repeat_rooms:'多场进场',chat:'发言',like:'点赞',follow:'关注',share:'分享',club_join:'加团',club_upgrade:'升级',gift_sender:'送礼'};
const engagementColumns=[['用户 · 平台 ID','identity'],['场次','rooms'],...Object.entries(engagementLabels).filter(([k])=>k!=='repeat_rooms').map(([k,label])=>[label,k])];

function EngagementBar({summary,kind,select,room}){
  if(!summary)return null;
  return <div className="engage-bar" aria-label="进场用户互动人数">
    {Object.entries(engagementLabels).map(([key,label])=>{
      if(key==='repeat_rooms'&&room)return null;
      const count=summary[key],base=summary.entry;
      const active=key===(kind||'entry');
      const missing=!count&&key!=='entry'&&key!=='repeat_rooms';
      return <button key={key} type="button" aria-pressed={active}
        disabled={missing&&!active}
        title={missing?'当前样本未观测到这类消息，无法确认实际人数':key==='entry'?'全部已识别进场用户':key==='repeat_rooms'?'在至少两场观测到进场的用户':'同场观测到进场及'+label+'消息的用户，点击筛选'}
        onClick={()=>select(active||key==='entry'?'':key)}>
        <span>{label}</span><b>{missing?'—':number(count)} <small>{missing?'未观测':'人'}</small></b>
        {!missing&&key!=='entry'&&base>0&&<small>{(count*100/base).toFixed(1)}%</small>}
      </button>;
    })}
  </div>;
}

function AudienceMix({data}){
  if(!data?.people)return null;
  const states=data.states;
  return <details className="audience-mix">
    <summary>画像分布 · {number(data.people)} 人　已点亮 {number(states.lit)}　城市已知 {number(data.city_known)} 人</summary>
    <div><b>灯牌状态</b> 已点亮 {number(states.lit)}　已加入未点亮 {number(states.unlit)}　无灯牌 {number(states.none)}　未知 {number(states.unknown)}</div>
    <div><b>财富等级</b>{data.wealth.map(w=><span key={w.label}>{w.label}　{number(w.n)} 人</span>)}{data.wealth_over>0&&<span>75 级以上　{number(data.wealth_over)} 人</span>}未知 {number(data.wealth_unknown)} 人</div>
    <div><b>资料城市 · 前 8</b>{data.cities.map(([city,n])=><span key={city}>{city}　{number(n)} 人</span>)}未知 {number(data.people-data.city_known)} 人</div>
    <small>按当前筛选结果的用户 ID 去重。城市取最近有效资料，不代表实时位置。</small>
  </details>;
}

function ProfileTable({data,empty,events,engagement,allCols,onLookup}){
  const [expanded,setExpanded]=useState(null);
  if(!data?.items.length)return <div className="chat-empty"><Icon name="people"/><span>{empty}</span></div>;
  const cols=events?EVENT_COLUMNS:engagement?engagementColumns:CORE_PROFILE_COLUMNS;
  return <table className={'entry-table profile-table '+(events?'profile-events':engagement?'engage-table':'profile-users')}>
    <thead><tr><th>序号</th>{cols.map(([label])=><th key={label}>{label}</th>)}</tr></thead>
    <tbody>{data.items.map((item,i)=>{
      const id=events?JSON.stringify([item.uid,item.kind,item.detail]):item.uid;
      const opened=expanded===id||(!events&&!engagement&&allCols);
      return <React.Fragment key={id}><tr>
        <td>{(data.page-1)*data.page_size+i+1}</td>
        {cols.map(([label,key])=>{
          const val=profileValue(item,key);
          if(key==='identity'&&(engagement||events)){
            const identity=[item.nickname,item.uid,item.display_id].filter(Boolean).join(' · ');
            return <td key={key} title={identity}>
              {item.uid?<><button className="text-button profile-direct" onClick={()=>onLookup(item)}
                title={identity+' · 查询发言'}><bdi>{item.nickname||'昵称未知'}</bdi>查发言 ›</button>
                <small>{item.uid}{item.display_id?' · '+item.display_id:''}</small></>:item.nickname||'—'}
            </td>;
          }
          if(events&&(key==='first_at'||key==='last_at')&&item[key]){
            return <td key={key} title={val}>{isoDay(Math.floor((item[key]*1000+8*3600000)/dayMs)).slice(5)} {clock(item[key])}</td>;
          }
          if(key==='identity')return <td key={key}><button className="text-button profile-name" aria-expanded={opened} disabled={allCols} onClick={()=>setExpanded(opened?null:id)}>
            <bdi>{item.nickname||'昵称未知'}</bdi> {opened?'▴':'▾'}<small>{item.uid}</small></button></td>;
          return <td key={key} title={val}>{key==='detail'&&item.detail?<button className="text-button profile-desc" aria-expanded={opened} onClick={()=>setExpanded(opened?null:id)}>{val}</button>:val}</td>;
        })}
      </tr>
      {opened&&<tr className="profile-expanded"><td colSpan={cols.length+1}>
        {!events&&item.uid&&<button className="text-button profile-lookup" onClick={()=>onLookup(item)}>查此人发言 ›</button>}
        {events?<div>{item.detail}</div>:<><div className="profile-activity">{Object.entries(item.actions||{}).map(([k,n])=><span key={k}>{KIND_TEXT[k]||k} <b>{number(n)}</b> 次</span>)}</div><dl>{[...PROFILE_COLUMNS,['首次观测','first_at'],['最近观测','last_at']].filter(([,key])=>item[key]!=null&&item[key]!=='').map(([label,key])=>
          <div key={key}><dt>{label}</dt><dd>{profileValue(item,key)}</dd></div>)}</dl></>}
      </td></tr>}</React.Fragment>;
    })}</tbody>
  </table>;
}

const KIND_TEXT={chat:'弹幕',entry:'进场',follow:'关注',share:'分享',like:'点赞',
  club_join:'加入粉丝团',club_upgrade:'粉丝团升级',contributor:'贡献榜',seat:'席位',
  gift_sender:'送礼人',gift_receiver:'收礼人',room_title:'直播标题',chat_meta:'弹幕属性',
  rich_text:'富文本',emoji:'表情',image:'图片',mention:'艾特的人'};

function ProfilePanel({row,rows,select,api,notify,lookup,onResume}){
  const [kind,setKind]=useState('');
  const [saving,setSaving]=useState(false);
  function lookupPerson(item){
    const day=beijingDay();
    lookup(row.id,{id:item.uid,nickname:item.nickname,room,mode:room?'session':'range',range:[day-6,day]});
  }
  const revision=String(row.profile_revision||0)+'/'+row.entry_enabled;
  const latest=useRef(revision);latest.current=revision;
  const [view,setView]=useState('people'),[allCols,setAllCols]=useState(false),[room,setRoom]=useState(''),[page,setPage]=useState(1);
  const [search,setSearch]=useState(''),[query,setQuery]=useState('');
  const [result,setResult]=useState(null),[error,setError]=useState('');
  const [exporting,setExporting]=useState(false),[refresh,setRefresh]=useState(0);
  const base='/api/streamers/'+row.id;
  useEffect(()=>{const t=setTimeout(()=>{if(search.trim()!==query){setQuery(search.trim());setPage(1);}},220);return ()=>clearTimeout(t);},[search,query]);
  const engagement=view==='engagement';
  const key=JSON.stringify([view,room,query,page,kind]);
  const filters=useMemo(()=>({room_id:room||undefined,query,page,view,kind:kind||undefined}),[room,query,page,view,kind]);
  useEffect(()=>{
    const controller=new AbortController(), rev=latest.current;
    setError('');
    api(base+'/profile-board','POST',filters,{signal:controller.signal})
      .then(d=>{if(!controller.signal.aborted){setResult({key,data:d,rev});if(d.page!==page)setPage(d.page);}})
      .catch(e=>{if(!controller.signal.aborted)setError(e.message);});
    return ()=>controller.abort();
  },[api,base,key,refresh,filters,page]);
  const data=result?.key===key?result.data:null;
  const sessions=result?.data.sessions||[],enabled=Boolean(data?.enabled??row.entry_enabled);
  const dirty=!!data&&revision!==result.rev;
  useEffect(()=>{
    if(!dirty||error)return;
    const t=setTimeout(()=>setRefresh(n=>n+1),data.total>30000?15000:6000);
    return()=>clearTimeout(t);
  },[dirty,error,result]);
  async function toggle(){
    setSaving(true);
    try{await setCapture(api,row.id,!enabled);setRefresh(n=>n+1);}
    catch(e){notify(e.message);}finally{setSaving(false);}
  }
  const pages=Math.max(1,Math.ceil((data?.matches||0)/(data?.page_size||50)));
  async function exportBoard(){
    setExporting(true);
    try{
      const csv=await api(base+'/profile-board/export','POST',filters,{asBlob:true});
      const name=(row.nickname||'主播').replace(/[\\/:*?"<>|\x00-\x1f]/g,'_').slice(0,48);
      downloadFile(`扩展画像-${name}-${view==='people'?'用户画像':engagement?'进场互动':'事件明细'}.csv`,csv);
    }catch(e){notify(e.message);}finally{setExporting(false);}
  }
  const empty=error?'暂时无法读取看板':!data?'正在读取…':query?'没有匹配的数据':'暂无观测记录';
  return <>
    <div className="chat-controls">
      <div className="chat-selectors">
        <label>主播<select value={row.id} onChange={e=>select(e.target.value)} aria-label="选择主播">
          {rows.map(r=><option key={r.id} value={r.id}>{r.nickname||r.id}{r.entry_enabled?' · 已开启':''}</option>)}
        </select></label>
        <label>视图<select value={view} onChange={e=>{setView(e.target.value);setPage(1);setKind('');setSearch('');setQuery('');}} aria-label="视图">
          <option value="people">用户画像</option><option value="engagement">进场互动</option><option value="events">事件明细</option></select></label>
        <label>场次<select value={room} onChange={e=>{setRoom(e.target.value);setPage(1);setKind('');}} aria-label="场次">
          <option value="">近 7 天全部场次</option>{sessions.map(s=><option key={s.room_id} value={s.room_id}>{dateTime(s.first_at)} 起</option>)}</select></label>
        <label className="chat-switch" title="与进场分析共用开关"><input type="checkbox" checked={enabled} disabled={saving} onChange={toggle}/>进场与画像{enabled&&!row.enabled?'（已暂停）':''}</label>
        {!row.enabled&&enabled&&onResume&&<button type="button" className="text-button chat-resume" onClick={()=>onResume(row)}>恢复监控</button>}
      </div>
      <div className="chat-actions">
        {view==='people'&&<button type="button" className="button secondary" onClick={()=>{setView('engagement');setSearch('');setQuery('');setPage(1);}}>进场互动</button>}
        {view==='people'&&<button type="button" className="button secondary" aria-pressed={allCols}
          onClick={()=>setAllCols(v=>!v)}><Icon name="columns-gap"/>{allCols?'收起属性':'展开属性'}</button>}
        <button type="button" className="button secondary" onClick={()=>setRefresh(n=>n+1)}><Icon name="arrow-clockwise"/>刷新</button>
        <button type="button" className="button primary" disabled={exporting||!data?.matches||!!error||search.trim()!==query}
          title="导出当前条件的全部匹配页" onClick={exportBoard}><Icon name="download"/>{exporting?'正在导出…':'导出 CSV'}</button>
      </div>
    </div>
    {view==='people'&&<AudienceMix data={data}/>}
    {engagement&&<EngagementBar summary={data?.summary} kind={kind} room={room} select={k=>{setPage(1);setKind(k);}}/>}
    {!engagement&&!!(data?.kinds?.length||kind)&&<div className="profile-kinds" aria-label="事件类型汇总">
      {kind&&<button className="profile-kind" onClick={()=>{setKind('');setPage(1);}}>清除 · {KIND_TEXT[kind]} ×</button>}
      {data?.kinds?.map(k=><button key={k.kind} className="profile-kind" aria-pressed={kind===k.kind}
        onClick={()=>{if(view==='people'){setSearch('');setQuery('');}setView('events');setKind(kind===k.kind?'':k.kind);setPage(1);}}>
        <b>{k.label||KIND_TEXT[k.kind]||k.kind}</b> {number(k.times)} 次 / {number(k.people)} 人</button>)}
    </div>}
    <div className="entry-table-head">
      <span className="matched">匹配 {number(data?.matches)} {view==='events'?'条':'人'} · {engagement?'表内为观测次数，点击上方人数筛选':view==='people'?'点击昵称展开属性':'去重用户 '+number(data?.event_people)+' 人'}</span>
      <input type="search" placeholder={engagement?'昵称 / 抖音号 / 平台 ID':view==='people'?'昵称 / 抖音号 / ID / 城市':'昵称 / 平台 ID / 事件 / 明细'} aria-label="搜索扩展画像"
        value={search} onChange={e=>setSearch(e.target.value)} maxLength={128}/>
    </div>
    {error&&<p className="error" role="alert">{error}{data?' · 显示上次读取结果':''} <button className="text-button" onClick={()=>setRefresh(n=>n+1)}>重试</button></p>}
    {!!data?.skipped&&<p className="error">本次运行有 {number(data.skipped)} 条消息超出处理限制，未计入看板。</p>}
    <div className="entry-scroll profile-scroll" tabIndex={0} aria-label="扩展画像明细">
      <ProfileTable key={key} onLookup={lookupPerson} data={data} empty={empty} events={view==='events'} engagement={engagement} allCols={allCols}/>
    </div>
    <footer className="chat-footer">
      <div>{engagement?'同场匹配进场 ID，占比按进场人数计算。点赞与送礼按消息计，送礼需开启礼物监控。— 表示未观测到。':'按平台 ID 去重，展示最近有效属性。一次观测可含多种事件。点事件标签可筛选，点击明细可展开。'}</div>
      <div className="chat-pager">
        <span>{number(data?.matches)} {view==='events'?'条':'人'}</span>
        <button className="button secondary" disabled={page<=1||!data} onClick={()=>setPage(page-1)}>上一页</button>
        {page} / {pages}
        <button className="button secondary" disabled={page>=pages||!data} onClick={()=>setPage(page+1)}>下一页</button>
      </div>
    </footer>
  </>;
}

export function ProfileBoard({Modal,rows,initialId,api,notify,lookup,onResume,onClose}){
  const [selected,setSelected]=useState(()=>initialId||rows.find(r=>r.entry_enabled)?.id||rows[0]?.id);
  const row=rows.find(r=>r.id===selected)||rows[0];
  return <Modal title="扩展用户画像" icon="people" className="entry-board profile-board" closeText onClose={onClose}>
    {row?<>
      <ProfilePanel key={row.id} {...{row,rows,api,notify,lookup,onResume}} select={setSelected}/>
    </>:<p>请先在监控列表添加主播。</p>}
  </Modal>;
}
