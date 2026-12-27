import React,{memo,useEffect,useMemo,useRef,useState} from 'react';
import {scoreCompact,scoreText,scoreRatio,scoreInteger,remainingSeconds,pkSides,pkPhase,scoreCoverage,confirmedResultLabels,pkOutcome,nativePlacement,monitoredPKScore} from './pk-format.mjs';
import {dateTime,clock} from './formatting.mjs';
import './pk.css';

function Score({value,display,team=false,reading,finished=false}){
  const label=team?'队伍总分':'个人积分';
  const text=display?.trim();
  const known=scoreInteger(value)!==null;
  const last=reading?.last_observed_value;
  const observed=!known&&scoreInteger(last)!==null;
  const at=reading?.last_observed_at?clock(reading.last_observed_at):'';
  const note=reading?.value_conflict?'终分有冲突':finished?(team?'队伍终分未确认':'个人终分未确认'):`${label}待确认`;
  if(observed&&!text){
    return <span className="pk-score pk-observed" title={note}>
      <small>末次实时{at&&` · ${at}`}{finished?' · 非终分':''}</small>
      <strong>{scoreInteger(last)<10000?scoreText(last):scoreCompact(last)}</strong>{scoreInteger(last)>=10000&&<small>{scoreText(last)}</small>}
    </span>;
  }
  return <span className="pk-score" title={team ? '队伍总分' : undefined}>
    <strong>{known?(scoreInteger(value)<10000?scoreText(value):scoreCompact(value)):text||'—'}</strong>
    {(!known||scoreInteger(value)>=10000)&&<small>{known?scoreText(value):/^(领先|落后)/.test(text||'')?`平台分差 · ${note}`:note}</small>}
    {observed&&<small>末次实时{at&&` ${at}`} · {scoreText(last)}{finished?'（非终分）':''}</small>}
  </span>;
}
function Outcome({record}){
  const {label,tone,title}=pkOutcome(record);
  return <span className={`pk-result ${tone}`} title={title}>{label}</span>;
}
export const PKCell=memo(function PKCell({row,onOpen,part}){
  const current=row.pk?.current,s=row.pk?.summary;
  return <button className="pk-cell" onClick={()=>onOpen(row.id)} aria-label={`查看${row.nickname}PK详情`}>
    {part!=='score'&&<span className={`pk-pill ${current?.state==='active'?'active':''}`}>{pkPhase(current)}</span>}
    {part!=='state'&&(current&&(!part||current.state==='active')?<Score {...monitoredPKScore(current)}/>:part==='score'?'—':null)}
    {!part&&<small>{s?.rounds?`已观测${s.rounds}次 · ${s.wins}胜${s.losses}负${s.draws}平`:'查看PK记录'}</small>}
  </button>;
});
function Countdown({record}){
  const [now,setNow]=useState(()=>Date.now()/1000);
  useEffect(()=>{if(record?.state!=='active')return;const timer=setInterval(()=>setNow(Date.now()/1000),1000);return()=>clearInterval(timer);},[record?.state]);
  const remaining=remainingSeconds(record,now),stale=record?.state==='active'&&remaining===null&&now-record.updated_at>30;
  return <span className={`pk-countdown ${stale?'stale':''}`}>{stale?'信号待确认':remaining===null?pkPhase(record):remaining===0?'等待结算':`${Math.floor(remaining/60)}:${String(remaining%60).padStart(2,'0')}`}</span>;
}
function average(s){
  const n=scoreInteger(s?.sum);if(n==null||!Number.isInteger(s.count)||s.count<=0)return '—';
  const rounded=(n*100n+BigInt(s.count)/2n)/BigInt(s.count);
  return `${(rounded/100n).toLocaleString('en-US')}.${String(rounded%100n).padStart(2,'0')}`;
}
function SessionSummary({summary:s,basis}){
  const missing=s?.interrupted_rounds??0;
  const unresolved=(s?.unknown_results??0)-missing;
  return <><div className="pk-summary">
    {[['已观测',s?.rounds??0],['胜 / 负 / 平',`${s?.wins??0} / ${s?.losses??0} / ${s?.draws??0}`],['胜率',s?.win_rate==null?'—':`${(s.win_rate*100).toFixed(1)}%`],['累计积分',scoreCompact(s?.cumulative_score)],['最高积分',scoreCompact(s?.peak_score)],['平均积分',average(s?.average_score)]].map(([label,value])=><div key={label}><small>{label}</small><strong>{value}</strong></div>)}
  </div><p className="pk-scope">{basis||'本场已观测PK · 积分只统计已确认个人结算'}{scoreCoverage(s)?` · ${scoreCoverage(s)}`:''}{missing>0?` · ${missing} 场未收到结算`:''}{unresolved>0?` · ${unresolved} 场胜负待确认`:''}</p></>;
}
function coverageLabel(record){
  if(record.coverage_gap || record.state==='interrupted')return '观测中断';
  if(!record.start_observed)return '中途接入';
  return record.finish_observed?'已收起止':record.state==='active'?'已收开局':'缺结算';
}

function SettlementStatus({record}){
  if(record?.state!=='finished')return null;
  const exact=record.players.filter(p=>p.score?.exact&&p.score?.value!=null).length;
  const ok=record.own_score!=null;
  return <div className="pk-evidence" aria-label="本轮结算依据">
    <span>观测 · {coverageLabel(record)}</span>
    <span className={record.result==='unknown'?'pending':''}>胜负 · {record.result==='unknown'?'待确认':'已确认'}</span>
    <span className={!ok?'pending':''}>本人终分 · {ok?'已确认':'未确认'}</span>
    <span className={exact<record.players.length?'pending':''}>已确认终分 {exact} / {record.players.length} 人</span>
    {!ok&&<small>缺少可核验的本人终局整数，分差和实时分不计入累计。</small>}
  </div>;
}

function Arena({record,Avatar}){
  const sides=useMemo(()=>pkSides(record),[record]);
  const contenders=sides.filter(s=>!s.pending),ranking=sides.some(s=>s.ranking);
  const compare=!ranking&&contenders.length===2&&contenders[0].own;
  const ratio=compare?scoreRatio(contenders[0].score,contenders[1].score):null;
  const fresh=record?.state!=='active'||remainingSeconds(record)!=null||Date.now()/1000-record.updated_at<=30;
  const missing=contenders.filter(side=>scoreInteger(side.score)===null);
  const missingSide=missing.length===1?(missing[0].own?'我方':'对方'):'双方';
  const unavailable=record?.state==='finished'
    ? `${missingSide}${contenders[0]?.team?'队伍':'个人'}终分未确认，无法计算最终分差`
    : contenders[0]?.team?'等待双方队伍总分以计算分差':'等待双方个人积分以计算分差';
  function member(p,individual=false){
    const rank=individual?nativePlacement(p):null;
    return <div className={`pk-member ${p.anchor_id===record.anchor_id?'is-own':''}`} key={p.anchor_id}>
      {individual&&<span className="pk-placement">{rank?`第${rank}名`:'名次待确认'}</span>}
      <Avatar src={p.avatar} name={p.nickname||p.anchor_id}/><strong title={p.nickname}>{p.nickname||`主播 ${p.anchor_id}`}{p.anchor_id===record.anchor_id&&<small>我方</small>}</strong>
      <Score value={p.score?.value} display={p.score?.display} reading={p.score} finished={record.state==='finished'}/>
      {record.state==='finished'&&confirmedResultLabels[p.result]&&<span className={`pk-result ${p.result}`}>{confirmedResultLabels[p.result]}</span>}
    </div>;
  }
  return <>
    {record&&<div className="pk-arena-heading"><div><span className={`pk-pill ${record?.state==='active'?'active':''}`}>{pkPhase(record)}</span>{record&&<small>回合 {record.battle_id} {'· '+coverageLabel(record)}</small>}{record&&record.state!=='active'&&<Outcome record={record}/>}</div>{record.state==='active'&&<Countdown record={record}/>}</div>}
    {sides.length?<><div className={`pk-arena ${ranking?'pk-ranking':''}`}>
      {sides.map(side=><div className={`pk-side side-${side.color} ${side.team?'pk-team-side':''} ${side.pending?'pk-unassigned':''}`} key={side.key}>
        {side.team?<><div className="pk-team-heading"><small>{side.own?'我方':contenders.some(s=>s.own)?'对方':'归属待确认'} · 原生队伍 {side.key.replace('team:','')}</small><Score value={side.score} display={side.display} team finished={record.state==='finished'}/></div><div className="pk-members">{side.players.map(p=>member(p))}</div></>:
          side.pending?<><small className="pk-team">队伍待确认</small><div className="pk-members">{side.players.map(p=>member(p))}</div></>:
          ranking?side.players.map(p=>member(p,true)):<><div className="pk-identities">{side.players.map(p=><div className="pk-identity" key={p.anchor_id}><Avatar src={p.avatar} name={p.nickname||p.anchor_id}/><strong title={p.nickname}>{p.nickname||`主播 ${p.anchor_id}`}</strong></div>)}</div><Score value={side.score} display={side.display} reading={side.players[0]?.score} finished={record.state==='finished'}/></>}
      </div>)}
    </div>{compare&&<div className="pk-comparison">{ratio&&<div className="pk-ratio" aria-label="双方积分比例">{fresh&&ratio?.percent!=null&&<span style={{width:`${ratio.percent}%`}}/>}</div>}<small>{!fresh?'实时信号已过期，保留上次积分':ratio?ratio.leader==='tie'?'双方积分相同':`${ratio.leader==='left'?'蓝方':'红方'}领先 ${ratio.gap} 分`:unavailable}</small></div>}</>:<div className="pk-empty"><i className="bi bi-broadcast"/><p>等待原生PK消息</p><small>复用当前轻量连接，未观测不代表没有PK。</small></div>}
    {record&&<p className="pk-scope">{dateTime(record.started_at)} 开始 · {record.state==='finished'?`${dateTime(record.finished_at)} 结束`:record.state==='interrupted'?'显示最后观测比分':'平台时间倒计时'}{record.coverage_gap?' · 观测存在缺口':''}{ranking?' · 个人赛按原生名次排列':''}</p>}
  </>;
}

function ContributionBoard({ record, historical, api }) {
  const [anchor, setAnchor] = useState(record.anchor_id);
  const [archived, setArchived] = useState(null);
  const [view, setView] = useState(null);
  const [expanded, setExpanded] = useState(false);
  const players = record.players || [];
  const selected = players.some(player => player.anchor_id === anchor) ? anchor : record.anchor_id;
  const query = historical && (record.has_contribution_ranks || record.has_observed_contribution_ranks) ? new URLSearchParams({
    streamer_id: record.streamer_id, room_id: record.room_id, battle_id: record.battle_id,
  }).toString() : null;
  const revision = query ? record.updated_at : null;

  useEffect(() => {
    if (!query) return;
    const abort = new AbortController();
    const load = api
      ? api(`/api/pk/round?${query}`, 'GET', undefined, { signal: abort.signal })
      : fetch(`/api/pk/round?${query}`, { signal: abort.signal, cache: 'no-store' }).then(response => {
          if (!response.ok) throw new Error('PK 贡献榜读取失败');
          return response.json();
        });
    load
      .then(round => {
        if (!abort.signal.aborted) setArchived({ revision, query, round });
      })
      .catch(() => {
        if (!abort.signal.aborted) setArchived({ revision, query, failed: true });
      });
    return () => abort.abort();
  }, [query, revision, api]);

  const response = query && archived?.query === query && archived.revision === revision ? archived : null;
  const source = historical ? response?.round : record;
  const preview = source?.segment_contribution_ranks;
  const processFor = id => preview?.[id] || source?.observed_contribution_ranks?.[id];
  const snapshot = processFor(selected);
  const observed = snapshot?.entries || [];
  const final = source?.contribution_ranks?.[selected]?.entries || [];
  const showObserved = observed.length > 0 && (!final.length || (view == null ? observed.length > final.length : view === 'observed'));
  const entries = showObserved ? observed : final;
  const others = players.filter(player => player.anchor_id !== selected && processFor(player.anchor_id)?.entries?.length);
  const missing = record.coverage_gap ? '本轮观测有中断'
    : record.start_observed === false ? '未观测到开局' : '没有可核验的过程榜';
  const waiting = {
    pending: '已收到过程榜，等待同一回合后续比分核验',
    empty: '已收到榜单消息，这位主播暂无可用名次',
    timing: '过程榜缺少同轮时间证据，等待下一份榜单',
    unverified: '过程榜格式或参赛名单暂无法核实',
  }[source?.process_rank_status?.[selected]] || '暂未收到本轮可核验的过程榜，比分与排名分别下发';
  const empty = query && !response ? '正在读取贡献榜…'
    : response?.failed ? '贡献榜读取失败，请刷新本轮记录'
    : record.state === 'active' ? waiting
    : '这位主播没有可核验的贡献排名';
  const hint = showObserved
    ? `截至 ${clock(snapshot.at)} · ${record.finished_at>=snapshot.at?'距结束 '+Math.floor((record.finished_at-snapshot.at)/60)+'分'+Math.floor((record.finished_at-snapshot.at)%60)+'秒 · ':''}${snapshot.partial ? (preview?.[selected] ? '中途观测片段，待结算核对' : '中途观测片段，非最终排名') : '该主播最近一次有效快照，非最终排名'}`
    : observed.length ? '平台结算下发的名次，可能只含部分观众'
    : `仅收到结算榜 ${final.length} 名 · ${missing}`;
  function choose(next) {
    setView(next);
    setExpanded(false);
  }
  return <section className="pk-contribution" aria-label="本轮 PK 贡献榜">
    <div className="pk-contribution-heading">
      <h3>本轮 PK 贡献榜</h3>
      {players.length > 1 && <select aria-label="贡献榜主播" value={selected} onChange={event => {setAnchor(event.target.value);choose(null);}}>
        {players.map(player => <option key={player.anchor_id} value={player.anchor_id}>
          {player.nickname || `主播 ${player.anchor_id}`}{processFor(player.anchor_id)?.entries?.length ? ` · 过程 ${processFor(player.anchor_id).entries.length} 名` : ''}
        </option>)}
      </select>}
    </div>
    {!observed.length && others.length > 0 && <button className="pk-other-board" onClick={() => {setAnchor(others[0].anchor_id);choose(null);}}>
      {others.length} 位其他主播有过程榜，查看{others[0].nickname || '首位主播'} →
    </button>}
    {entries.length ? <>
      <div className="pk-rank-switch" role="group" aria-label="贡献榜来源">
        {observed.length > 0 && <button aria-pressed={showObserved} onClick={()=>choose('observed')}>过程榜 · {observed.length} 名</button>}
        {final.length > 0 && <button aria-pressed={!showObserved} onClick={()=>choose('final')}>结算榜 · {final.length} 名</button>}
      </div>
      <p className="pk-rank-source">{hint}
        {showObserved && entries.some(entry=>entry.identity_unconfirmed) &&
          <span className="pk-shared-id">部分标识重复，按平台名次展示，不计去重人数。</span>}
      </p>
      <div key={selected + (showObserved ? '/observed' : '/final')} className={`pk-contribution-scroll${expanded?' expanded':''}`} tabIndex={0} aria-label="本轮贡献名次"><table>
        <thead><tr><th scope="col">名次</th><th scope="col">观众昵称</th><th scope="col">贡献积分</th></tr></thead>
        <tbody>{entries.map(entry => <tr key={entry.rank}>
          <td>{entry.rank}</td><td title={entry.nickname || undefined}>{entry.nickname || '未返回昵称'}
            {entry.identity_unconfirmed&&<i className="bi bi-info-circle pk-repeat-id" aria-label="身份待核" title="此名次与其他行标识相同，无法确认是否为不同观众"/>}</td>
          <td>{entry.score == null ? '未返回' : scoreText(entry.score)}</td>
        </tr>)}</tbody>
      </table></div>
      {entries.length>5 && <button className="pk-rank-expand" aria-expanded={expanded} onClick={()=>setExpanded(v=>!v)}>
        {expanded?'收起排名':`展开全部 ${entries.length} 名`} <i aria-hidden="true" className={expanded?'bi bi-chevron-up':'bi bi-chevron-down'}/>
      </button>}
    </> : <p className="pk-contribution-empty">{empty}</p>}
  </section>;
}

export function PKPanel({Modal,Avatar,api,rows,initialId,detail,subscribePK,onAnalysis,onClose}){
  const body=useRef(null);
  const [anchor,setAnchor]=useState(initialId||''),[day,setDay]=useState(''),[opponent,setOpponent]=useState(''),[query,setQuery]=useState(''),[page,setPage]=useState(1);
  const [history,setHistory]=useState(null),[error,setError]=useState(''),[selected,setSelected]=useState(null),[anchors,setAnchors]=useState(rows),[refresh,setRefresh]=useState(0);
  useEffect(()=>{
    const abort=new AbortController();
    const load=api?api('/api/pk/anchors','GET',undefined,{signal:abort.signal}):fetch('/api/pk/anchors',{signal:abort.signal}).then(r=>r.ok?r.json():Promise.reject());
    load.then(setAnchors).catch(()=>{});
    return()=>abort.abort();
  },[api]);
  useEffect(()=>{subscribePK(anchor||null);setSelected(null);return()=>subscribePK(null);},[anchor,subscribePK]);
  const live=detail?.streamer_id===anchor?detail:rows.find(r=>r.id===anchor)?.pk;
  const boundary=`${live?.current?.battle_id||''}:${live?.current?.state||''}:${live?.history_revision??''}`;
  useEffect(()=>{const abort=new AbortController();setError('');setHistory(null);
    const params=new URLSearchParams({page:String(page),page_size:'30',opponent:query});if(anchor)params.set('streamer_id',anchor);if(day)params.set('day',day);
    const load=api?api(`/api/pk/history?${params}`,'GET',undefined,{signal:abort.signal}):fetch(`/api/pk/history?${params}`,{signal:abort.signal,cache:'no-store'}).then(async r=>{const v=await r.json();if(!r.ok)throw Error(v.detail||'PK记录读取失败');return v;});
    load.then(result=>{
      if(abort.signal.aborted)return;
      setHistory(result);
      setSelected(prev=>prev?result.items.find(r=>r.anchor_id===prev.anchor_id&&r.room_id===prev.room_id&&r.battle_id===prev.battle_id)||null:null);
    }).catch(e=>{if(!abort.signal.aborted)setError(e.message);});return()=>abort.abort();
  },[anchor,day,query,page,boundary,refresh,api]);
  const exportParams=new URLSearchParams({page:String(page),opponent:query});if(anchor)exportParams.set('streamer_id',anchor);if(day)exportParams.set('day',day);if(history)exportParams.set('as_of',String(history.as_of));
  const chosen=selected||live?.current,chosenAnchor=anchors.find(a=>a.id===anchor);
  return <Modal title={chosenAnchor?`${chosenAnchor.nickname} · PK详情`:'PK监控与历史'} icon="lightning-charge" className="pk-modal" closeText onClose={onClose}>
    <div className="pk-body" ref={body} tabIndex={-1}>
      {selected&&<div className="pk-history-selection"><span>正在查看历史回合</span>
        {onAnalysis&&<button onClick={()=>onAnalysis(chosen)}>分析此轮</button>}
        <button onClick={()=>setSelected(null)}>返回当前PK</button></div>}
      <div className={chosen?'pk-round with-contribution':'pk-round'}>
        <div className="pk-round-details">
          <Arena record={chosen} Avatar={Avatar}/>
          <SettlementStatus record={chosen}/>
        </div>
        {chosen && <ContributionBoard key={JSON.stringify([chosen.anchor_id, chosen.room_id, chosen.battle_id])}
          record={chosen} historical={Boolean(selected)} api={api} />}
      </div>
      {!selected&&<SessionSummary summary={live?.summary} basis={live?.stats_basis}/>}
      <div className="pk-history-heading"><h3>PK历史记录</h3><div><button onClick={()=>setRefresh(v=>v+1)} aria-label="刷新PK记录"><i className="bi bi-arrow-clockwise"/></button><a className="button secondary" title="编号列按文本导入可保留全部位数" href={history?`/api/pk/export?${exportParams}`:undefined} download>导出本页</a></div></div>
      <form className="pk-filters" onSubmit={e=>{e.preventDefault();setSelected(null);setQuery(opponent.trim());setPage(1);setRefresh(v=>v+1);}}>
        <label>主播<select value={anchor} onChange={e=>{setSelected(null);setAnchor(e.target.value);setPage(1);}}><option value="">全部主播</option>{anchors.map(a=><option value={a.id} key={a.id}>{a.nickname}</option>)}</select></label>
        <label>北京时间日期<input type="date" value={day} onChange={e=>{setSelected(null);setDay(e.target.value);setPage(1);}}/></label>
        <label>对手<input placeholder="昵称包含" value={opponent} onChange={e=>setOpponent(e.target.value)}/></label><button className="button secondary" type="submit">查询</button>
      </form>
      {error&&<p className="error">{error}</p>}
      <div className="pk-history-scroll" tabIndex={0} aria-label="PK历史记录"><table className="pk-history"><thead><tr><th>对手 / 回合</th><th>开始 / 结束</th><th>结果</th><th>本人最终积分</th><th>观测</th></tr></thead><tbody>
        {history?.items.map(r=>{
          const personal=r.state==='finished'?r.players.find(p=>p.anchor_id===r.anchor_id)?.score:null;
          return <tr key={`${r.anchor_id}:${r.room_id}:${r.battle_id}`}><td><button onClick={()=>{setSelected(r);body.current.scrollTop=0;body.current.focus({preventScroll:true});}} title="查看独立回合详情">{r.players.filter(p=>p.anchor_id!==r.anchor_id).map(p=>p.nickname||p.anchor_id).join(' / ')||'身份未完整返回'}</button><small>{r.battle_id}</small></td>
            <td data-label="开始 / 结束">{dateTime(r.started_at)}<small>{dateTime(r.finished_at)}</small></td>
            <td data-label="结果"><Outcome record={r}/></td>
            <td data-label="本人最终积分"><Score value={r.state==='finished'?r.own_score:null} display={personal?.display} reading={personal} finished={r.state==='finished'}/></td>
            <td data-label="观测">{coverageLabel(r)}</td></tr>;
        })}
        {!history?.items.length&&<tr><td colSpan="5" className="pk-history-empty">{error?'读取失败，请刷新重试':history?'暂无匹配的已结束记录':'正在读取…'}</td></tr>}
      </tbody></table></div>
      <div className="pk-pager"><small>积分独立于礼物收入 · 共{history?.total??'—'}条</small><div><button disabled={page<=1} onClick={()=>{setSelected(null);setPage(v=>v-1)}}>上一页</button><span>{page} / {Math.max(1,Math.ceil((history?.total||0)/30))}</span><button disabled={!history||page*30>=history.total} onClick={()=>{setSelected(null);setPage(v=>v+1)}}>下一页</button></div></div>
    </div>
  </Modal>;
}
