import React, {useEffect, useMemo, useRef, useState} from 'react';
import {Avatar, Icon} from './MonitorValues.jsx';
import {dateTime, number} from './formatting.mjs';
import './fan-club-rank.css';

const RANK_API = '/api/fans/club-ranking';
const hasCount = value => Number.isSafeInteger(value) && value >= 0;

function waitForProfile(delay, signal) {
  return new Promise(resolve => {
    function finish() {
      clearTimeout(timer);
      signal.removeEventListener('abort', finish);
      resolve();
    }
    const timer = setTimeout(finish, delay);
    if (signal.aborted) finish();
    else signal.addEventListener('abort', finish, {once: true});
  });
}

function Count({value, at}) {
  return hasCount(value)
    ? <span title={at ? `${number(value)} · 取数于 ${dateTime(at)}` : undefined}>{number(value)}
        {at ? <small className="fan-club-observed">{dateTime(at)}</small> : null}
      </span>
    : <span className="workbench-unknown" title="暂未取得该项数据">—</span>;
}

export function FanClubRank({api, signedIn, onLogin}) {
  const [records, setRecords] = useState(null);
  const [view, setView] = useState(null);
  const [progress, setProgress] = useState('');
  const [error, setError] = useState('');
  const running = useRef(null);
  const refreshRevision = useRef(0);

  useEffect(() => {
    const controller = new AbortController();
    const {signal} = controller;
    let reading = false;
    let loaded = false;
    async function load() {
      if (reading || running.current || document.hidden) return;
      reading = true;
      const revision = refreshRevision.current;
      try {
        const snapshot = await api(RANK_API, 'GET', undefined, {signal});
        if (!signal.aborted && !running.current && revision === refreshRevision.current) {
          if (!loaded) setError('');
          setRecords(snapshot);
          loaded = true;
        }
      } catch (failure) {
        if (!signal.aborted && !loaded) setError(failure.message);
      } finally {
        reading = false;
      }
    }
    load();
    const timer = setInterval(load, 15000);
    return () => {
      clearInterval(timer);
      controller.abort();
      running.current?.abort();
    };
  }, [api]);

  const hasYesterday = records?.yesterday_items?.some(row => hasCount(row.lit_members));
  const shownView = view ?? (hasYesterday ? 'yesterday' : 'latest');
  const showingYesterday = shownView === 'yesterday';
  const shownItems = showingYesterday ? records?.yesterday_items : records?.items;
  const [sort,setSort]=useState('lit_members'),[history,setHistory]=useState(null);
  const rows=useMemo(()=>{
    const previous=new Map(records?.yesterday_items?.map(r=>[r.anchor_id,r]));
    return (shownItems||[]).map(r=>{
      const before=previous.get(r.anchor_id);
      const compare=r.observed_at&&before?.observed_at&&day(r.observed_at)-day(before.observed_at)===1;
      return {...r,ratio:ratio(r),change:compare?r.lit_members-before.lit_members:null,
        clubChange:compare?r.total_members-before.total_members:null,prior:compare?before.observed_at:null};
    }).sort((a,b)=>(b[sort]??-Infinity)-(a[sort]??-Infinity)||a.nickname.localeCompare(b.nickname,'zh-CN'));
  },[shownItems,records,sort]);
  const confirmed = rows.filter(row => hasCount(row.lit_members)).length;

  async function refresh() {
    if (running.current || !records?.items.length) return;
    const controller = new AbortController();
    const {signal} = controller;
    running.current = controller;
    refreshRevision.current += 1;
    setView('latest');
    setError('');
    const {generation, items} = records;
    const pending = items.map(row => ({row, due: 0}));
    try {
      while (pending.length && !signal.aborted) {
        pending.sort((left, right) => left.due - right.due);
        const {row, due} = pending.shift();
        const delay = due - performance.now();
        if (delay > 0) {
          setProgress(`已处理 ${items.length - pending.length - 1} / ${items.length} 位 · 等待主播资料查询间隔`);
          await waitForProfile(delay, signal);
        }
        if (signal.aborted) break;
        setProgress(`正在读取 ${row.nickname} · ${items.length - pending.length} / ${items.length}`);
        const result = await api(`${RANK_API}/${encodeURIComponent(row.anchor_id)}`, 'POST',
          {generation, resume: due > 0}, {signal});
        if (signal.aborted) break;
        setRecords(current => ({...current, items: current.items.map(
          item => item.anchor_id === result.anchor_id ? result : item)}));
        if (result.retry_seconds > 0) pending.push({row, due: performance.now() + result.retry_seconds * 1000});
      }
    } catch (failure) {
      if (!signal.aborted) setError(failure.message);
    } finally {
      running.current = null;
      if (!signal.aborted) setProgress('');
    }
  }

  function stopRefresh() {
    running.current?.abort();
    setProgress('');
  }

  if(history)return <ClubDays row={history} api={api} back={()=>setHistory(null)}/>;
  return <>
    <div className="fan-club-rank-toolbar">
      <div className="fan-club-rank-view">
        <div className="fan-club-rank-tabs" role="group" aria-label="排行日期">
          <button type="button" className="secondary" aria-pressed={showingYesterday}
            onClick={() => {setView('yesterday');if(sort==='change'||sort==='clubChange')setSort('lit_members');}} disabled={!records?.yesterday}>昨日</button>
          <button type="button" className="secondary" aria-pressed={!showingYesterday}
            onClick={() => setView('latest')} disabled={!records}>最近记录</button>
        </div>
        <span className="muted" role="status">
          {progress || (records ? `${showingYesterday ? `${records.yesterday} · ` : ''}${confirmed}/${rows.length} 位有点亮记录` : error ? '' : '正在读取本地排行…')}
        </span>
      </div>
      <select aria-label="点亮排行排序" value={sort} onChange={e=>setSort(e.target.value)}>
        <option value="lit_members">点亮人数 ↓</option><option value="ratio">点亮率 ↓</option><option value="total_members">粉丝团人数 ↓</option>
        {!showingYesterday&&<><option value="change">点亮净变化 ↓</option><option value="clubChange">团人数净变化 ↓</option></>}
      </select>
      {progress
        ? <button type="button" className="secondary" onClick={stopRefresh}>停止刷新</button>
        : <button type="button" className="primary" onClick={signedIn ? refresh : onLogin}
            disabled={signedIn && !records?.items.length}>
            <Icon name={signedIn ? 'arrow-clockwise' : 'person-circle'}/> {signedIn ? '刷新排行' : '登录后刷新'}
          </button>}
    </div>
    {error && <p className="form-error" role="alert">{error}</p>}
    <div className="fan-club-rank-scroll" tabIndex={0} aria-label="粉丝团点亮排行表">
      <table className="fan-club-rank-table">
        <thead><tr>
          <th scope="col">排名</th><th scope="col">主播</th><th scope="col">主播粉丝数</th>
          <th scope="col">粉丝团人数</th><th scope="col" >点亮灯牌人数</th><th>点亮率</th>{!showingYesterday&&<th>较昨日<br/>点亮 / 团人数</th>}<th>趋势</th>
        </tr></thead>
        <tbody>
          {rows.map((row, index) => <tr key={row.anchor_id}>
            <td className="fan-club-position">{row[sort]!=null ? index + 1 : '—'}</td>
            <th scope="row">
              <div className="fan-club-name">
                <Avatar small src={row.avatar} name={row.nickname}/>
                <div><strong title={row.nickname}>{row.nickname}</strong>
                  {row.notice && <small title={row.notice}>{row.notice}</small>}
                </div>
              </div>
            </th>
            <td data-label="主播粉丝数"><Count value={row.followers} at={row.followers_at}/></td>
            <td data-label="粉丝团人数"><Count value={row.total_members} at={row.observed_at}/></td>
            <td data-label="点亮灯牌人数" className="fan-club-lit"><Count value={row.lit_members} at={row.observed_at}/></td>
            <td data-label="点亮率">{percent(row.ratio)}</td>
            {!showingYesterday&&<td data-label="较昨日" title={row.prior?dateTime(row.prior)+' → '+dateTime(row.observed_at):'缺相邻快照'}>{signed(row.change)} / {signed(row.clubChange)}</td>}
            <td data-label="趋势"><button className="text-button" onClick={()=>setHistory(row)}>查看 ›</button></td>
          </tr>)}
          {records && !rows.length && <tr><td colSpan={showingYesterday?7:8} className="muted fan-club-empty">监控列表和灯牌主播库暂无主播</td></tr>}
        </tbody>
      </table>
    </div>
    <p className="muted fan-club-rank-note">
      {records?.yesterday && !hasYesterday && !showingYesterday ? `昨日 ${records.yesterday} 暂无点亮记录。` : ''}
      {records?.archive_hour != null ? `软件运行且账号有效时，北京时间 ${String(records.archive_hour).padStart(2,'0')}:00 起自动保存当日读数。` : ''}
      新主播在账号有效时排队补采，缺记录显示 —。数字下方为取数时间。
    </p>
  </>;
}

const day=at=>Math.floor((at+28800)/86400);
const ratio=r=>r.total_members>0&&hasCount(r.lit_members)?r.lit_members/r.total_members:null;
const percent=x=>x==null?'—':(100*x).toFixed(2)+'%';
const signed=x=>x==null?'—':(x>0?'+':'')+number(x);
function ClubDays({api,row,back}){
  const [days,setDays]=useState(7),[values,setValues]=useState(null),[error,setError]=useState('');
  useEffect(()=>{
    const c=new AbortController();
    setError('');setValues(null);
    api('/api/fans/history/'+encodeURIComponent(row.anchor_id)+'?days='+days,'GET',undefined,{signal:c.signal})
      .then(r=>{if(!c.signal.aborted)setValues(r);}).catch(e=>{if(!c.signal.aborted)setError(e.message);});
    return ()=>c.abort();
  },[days,api,row.anchor_id]);
  const peak=Math.max(1,...(values||[]).map(r=>r.lit_members));
  return <>
    <div className="insight-bar"><button className="secondary" onClick={back}>‹ 返回排行</button><b>{row.nickname}</b>
      <div className="segments">{[7,30].map(n=><button key={n} aria-pressed={days===n} onClick={()=>setDays(n)}>近 {n} 天</button>)}</div>
      <small>每日末次快照 · 只比较相邻日期，净变化不代表新增</small></div>
    <div className="insight-scroll"><table className="insight-table"><thead><tr><th>采样时间</th><th>粉丝团</th><th>团人数变化</th><th>点亮人数</th><th>点亮变化</th><th>点亮率</th></tr></thead>
    <tbody>{values?.map(r=><tr key={r.day}><td>{dateTime(r.observed_at)}</td><td>{number(r.total_members)}</td><td>{signed(r.club_change)}</td>
      <td><span className="compare-meter" style={{'--ratio':100*r.lit_members/peak+'%'}}>{number(r.lit_members)}</span></td>
      <td>{signed(r.change)}</td><td>{percent(ratio(r))}</td></tr>)}</tbody></table>
      {!values?.length&&<p>{error||(values?'暂无本地快照':'正在读取…')}</p>}</div></>;
}
