import React,{memo,useDeferredValue,useMemo,useRef,useState} from 'react';
import {Avatar,ApproximateRank,BoardSupporters,BoardSupporterGap,Delta,Icon,LastRankSample} from './MonitorValues.jsx';
import {FansLibraryShortcut} from './FansLibrary.jsx';
import {GrowthValue} from './GrowthValue.jsx';
import {clock,compact,number} from './formatting.mjs';
import {gapNumber} from './monitoring.mjs';
import {ResizeGrip} from './WorkbenchPreferences.jsx';

const EMPTY=[];

function sameFields(a,b) {
  return a===b || a&&b&&Object.keys(a).length===Object.keys(b).length&&Object.keys(a).every(key=>a[key]===b[key]);
}

function sameRow(a,b) {
  if(!a||Object.keys(a).length!==Object.keys(b).length)return false;
  return Object.keys(a).every(key=>key==='previous_gap'||key==='next_gap'?sameFields(a[key],b[key]):a[key]===b[key]);
}

function useBoardRows(rows) {
  const previous=useRef(new Map());
  return useMemo(()=>{
    const next=new Map();
    const result=rows.map(row=>{
      const id=row.anchor_id||row.room_id||row.rank;
      const old=previous.current.get(id);
      const item=sameRow(old,row)?old:row;
      next.set(id,item);
      return item;
    });
    previous.current=next;
    return result;
  },[rows]);
}

const RankRow=memo(function RankRow({row,kind,watched,adding,handler,library,notify,epoch,hour,updated,now}) {
  return <tr className={watched?'watched':''}>
    <td><span className={`rank rank-${row.rank}`}>{row.rank}</span><Delta value={row.rank_delta} suffix="位"/></td>
    <th scope="row"><div className="board-name"><Avatar src={row.avatar} name={row.nickname} small/>
      <div><strong title={row.nickname}>{row.nickname}</strong>{watched&&<small>已监控</small>}</div>
    </div></th>
    {kind==='popularity'&&<>
      <td><div className="metric-value">
        {row.value_approx?<ApproximateRank text={row.value_approx} at={row.value_approx_at} stale={row.value_stale} now={now} metric="popularity"/>:
          row.value_stale?<LastRankSample value={row.value_last} at={row.value_at} now={now}/>:<strong title={number(row.value)}>
          <GrowthValue value={row.value} scope={`board:popularity:${row.anchor_id}:${row.room_id}:${hour}:${row.value_source}:${row.value_provider}:popularity`}
            epoch={epoch} at={row.value_at??updated}>{row.value!=null?compact(row.value):row.value_display||'—'}</GrowthValue>
        </strong>}
        <Delta value={row.value_delta}/>
      </div></td>
      <td className="gap-cell" title="前十名与下一名的精确人气差值">{row.rank<=10?gapNumber(row.next_gap?.value):'—'}</td>
      <td><BoardSupporters row={row} epoch={epoch} hour={hour}/></td>
      <BoardSupporterGap row={row}/>
    </>}
    <td><div className="board-row-actions">
      <button className="text-button" aria-label={`${row.nickname}${watched?'已在监控':'添加监控'}`} disabled={watched||!row.url||adding}
        title={watched?'已在监控':'添加监控'} onClick={()=>handler.current.add(null,row.url)}>
        <Icon name={watched?'check2':'plus-lg'}/><span>{watched?'已在监控':'添加监控'}</span>
      </button>
      <FansLibraryShortcut compact row={row} board={kind} library={library} onError={notify}/>
    </div></td>
  </tr>;
});

function RankBoard({kind,data,watched,layout,update,epoch,now,handler,adding,library,notify,onTrends,suppressAuthError=false}) {
  const [search,setSearch]=useState(''),[onlyWatched,setOnlyWatched]=useState(false);
  const key=kind==='popularity'?'hour':'top';
  const label=key==='hour'?'小时人气榜':'全站百强';
  const rows=useBoardRows(data?.[kind]||EMPTY);
  const hour=data?.[`${kind}_hour_start`];
  const updated=key==='hour'?data?.updated_at:data?.top100_updated_at;
  const folded=layout.collapsed[key];
  const height=layout.heights[key];
  const query=useDeferredValue(search.trim().toLocaleLowerCase());
  const isWatched=row=>watched.anchors.has(String(row.anchor_id))||Boolean(row.web_rid&&watched.rooms.has(String(row.web_rid)));
  const visible=rows.filter(row=>(!query||row.nickname.toLocaleLowerCase().includes(query))&&(!onlyWatched||isWatched(row)));
  return <section className="panel workbench-panel workbench-rank" aria-label={label} data-board={key}>
    <div className="workbench-panel-heading">
      <h2><Icon name={key==='hour'?'bar-chart-line':'trophy'}/> {label}</h2><span className="muted">{hour?`${clock(hour).slice(0,5)}–${clock(hour+3600).slice(0,5)} · `:''}更新 {clock(updated)}</span>
      {key==='hour'&&<button type="button" className="text-button push-right rank-trend-trigger" onClick={onTrends}>
        <Icon name="graph-up"/> 折线图</button>}
      <button className={'text-button'+(key==='top'?' push-right':'')} aria-label={`${folded?'展开':'折叠'}${label}`} aria-expanded={!folded}
        onClick={()=>update(old=>({collapsed:{...old.collapsed,[key]:!folded}}))}>{folded?'展开':'折叠'}</button>
    </div>
    {!folded&&<>
      <div className="workbench-filters rank-filters">
        <input aria-label={`搜索${label}主播`} placeholder="搜索榜单主播" value={search} onChange={event=>setSearch(event.target.value)}/>
        <label><input type="checkbox" checked={onlyWatched} onChange={event=>setOnlyWatched(event.target.checked)}/>仅看已监控</label>
        <span className="muted">{visible.length} 位</span>
      </div>
      {data?.[`${kind}_stale`]&&<p className="workbench-warning">{data?.[`${kind}_historical`]?'当前小时待更新 · 显示历史榜单':'待更新 · 显示本小时最后一次有效结果'}</p>}
      {data?.error&&!(suppressAuthError&&/登录/.test(data.error))&&<p className="workbench-warning">{data.error}</p>}
      <div className="workbench-table-scroll rank-scroll" tabIndex={0} aria-label={`${label}滚动区`} style={height?{height,maxHeight:height}:undefined}>
        <table className={`boards-table rank-table rank-${key}`}>
          <colgroup><col className="rank-place"/><col className="rank-anchor"/>
            {key==='hour'&&<><col className="rank-value"/><col className="rank-gap"/><col className="rank-value"/><col className="rank-gap"/></>}
            <col className="rank-actions"/>
          </colgroup>
          <thead><tr><th scope="col">排名</th><th scope="col">主播</th>
            {key==='hour'&&<><th scope="col">人气值</th><th scope="col">人气差</th><th scope="col">助力人数</th><th scope="col">助力差</th></>}
            <th scope="col">操作</th></tr></thead>
          <tbody>{visible.map(row=><RankRow key={row.anchor_id||row.room_id||row.rank} row={row} kind={kind} watched={isWatched(row)} adding={adding}
            handler={handler} library={library} notify={notify} epoch={epoch} hour={hour} updated={row.value_at==null||row.supporters_at==null?updated:null}
            now={row.value_stale||row.supporters_stale?now:null}/>)}</tbody>
        </table>
        {!visible.length&&<div className="workbench-empty">{rows.length?'没有匹配的主播':'等待有效榜单数据'}</div>}
      </div>
      <ResizeGrip label={`调整${label}高度`} min={130} max={1180} measure={element=>Math.round(element.previousElementSibling.clientHeight)}
        onChange={value=>update(old=>({heights:{...old.heights,[key]:value}}))}/>
    </>}
  </section>;
}

export const RankBoards=memo(function RankBoards({data,rows,layout,update,pane,onPane,...props}) {
  const watchedKey=rows.map(row=>`${row.anchor_id}:${row.web_rid}`).join(',');
  const watched=useMemo(()=>({anchors:new Set(rows.map(row=>String(row.anchor_id))),rooms:new Set(rows.map(row=>String(row.web_rid)))}),[watchedKey]);
  const area=useRef(null);
  if(pane)return <section className="desk-rank" aria-label="榜单速览">
    <div className="desk-tabs" role="group" aria-label="侧边榜单">
      {[['popularity','小时人气榜'],['top100','全国百强']].map(([id,label])=>
        <button key={id} aria-pressed={pane===id} onClick={()=>onPane(id)}>{label}</button>)}
      <button className="desk-more" onClick={()=>update({mode:'boards'})} title="并排查看双榜">双榜 <Icon name="arrow-up-right"/></button>
    </div>
    <RankBoard key={pane} kind={pane} data={data} watched={watched} layout={layout} update={update} {...props}/>
  </section>;
  return <div ref={area} className={`workbench-boards ${layout.mode==='boards'?' dedicated':''}`} style={{'--rank-split':`${layout.split}fr`,'--rank-rest':`${100-layout.split}fr`}}>
    <RankBoard kind="popularity" data={data} watched={watched} layout={layout} update={update} {...props}/>
    <ResizeGrip label="调整双榜宽度比例" axis="x" value={layout.split} min={34} max={72}
      scale={area.current?100/Math.max(600,area.current.clientWidth):.075}
      onChange={split=>update({split})}/>
    <RankBoard kind="top100" data={data} watched={watched} layout={layout} update={update} {...props}/>
  </div>;
});
