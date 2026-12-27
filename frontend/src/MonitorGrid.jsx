import React,{memo,useDeferredValue,useLayoutEffect,useMemo,useRef,useState} from 'react';
import {Avatar,Icon,MetricValue,MonitorPopularity} from './MonitorValues.jsx';
import {TodayGiftValue,LiveState} from './Reports.jsx';
import {LiveCheck} from './LiveCheck.jsx';
import {GiftList} from './GiftList.jsx';
import {PKCell} from './PKPanel.jsx';
import {FansLibraryShortcut} from './FansLibrary.jsx';
import {ChatShortcut} from './ChatBoard.jsx';
import {EntryShortcut} from './EntryBoard.jsx';
import {compact,dateTime,number} from './formatting.mjs';
import {moveItem} from './monitoring.mjs';
import {COLUMNS,STATUS_FILTERS,matchesStatus,rowRanks,tagsFor,workbenchRows} from './workbench.mjs';
import {ResizeGrip} from './WorkbenchPreferences.jsx';
import {onlineChange, rateText, recentLikeRate, signedMetric} from './session-insights.mjs';
import {useValuation} from './Valuation.jsx';
import {yuanText} from './valuation.mjs';

import {columnWidth as width,fitMetrics} from './column-fit.mjs';

const EMPTY=[];

const cellText=value=>value==null?'—':number(value);

function EstimatedIncome({id,row}) {
  const valuation=useValuation();
  const value=COLUMNS[id].value(row,null,valuation);
  const fullScope=row.gift_scope==='room';
  if(value==null)return <span className="workbench-unknown" title={id==='incomeAfterTax'&&valuation.effective_tax_percent==null?'请在金额折算中设置有效税率':'暂无可折算的已知礼物金额'}>—</span>;
  const scope=fullScope?'全厅':'主账号';
  const basis=row.today_gifts?.unpriced_quantity>0?'已定价部分':'已入库礼物';
  return <span className="workbench-income" title={`${scope}${basis} · 预计 ${yuanText(value)} · 实际结算以平台账单为准`}>
    ≈ {yuanText(value,true)}<small>{fullScope?'全厅估算':'估算'}</small>
  </span>;
}

function MetricCell({id,row,hour,top,epoch,handler,api,guest,busy}) {
  switch(id) {
    case 'status': return !row.enabled?<span className="muted">已暂停</span>:<div className="workbench-status"><LiveState row={row}/>
      <LiveCheck row={row} now={Date.now()/1000} api={api} guest={guest} onGuestVerify={handler.current.guest} compact/>
    </div>;
    case 'popularity': return <MonitorPopularity row={row} epoch={epoch}/>;
    case 'online': case 'supporters':
      return <MetricValue row={row} metric={id} epoch={epoch} compactSupporters/>;
    case 'giftStatus': return <label className="workbench-gift-status" title={row.gift_error_code||row.gift_error_type||row.gift_status_text}>
      <input type="checkbox" aria-label={`礼物监控${row.nickname}`} checked={Boolean(row.gift_enabled)} disabled={busy} onChange={()=>handler.current.gift(row)}/>
      <span>{!row.enabled?(row.gift_enabled?'已暂停':'已关闭'):row.gift_status_text==='礼物采集中'?'采集中':row.gift_status_text==='礼物关闭'?'已关闭':row.gift_status_text}</span></label>;
    case 'chats': return <button className="text-button" onClick={()=>handler.current.chat(row.id)} title="已观测弹幕条数 · 打开弹幕看板">{number(COLUMNS.chats.value(row))}</button>;
    case 'gifts': return <GiftList epoch={epoch} row={row} onOpen={handler.current.open}/>;
    case 'giftValue': return <TodayGiftValue row={row} onOpen={handler.current.report} summary/>;
    case 'incomeBeforeTax': case 'incomeAfterTax': return <EstimatedIncome id={id} row={row}/>;
    case 'pkState': return <PKCell row={row} onOpen={handler.current.pk} part="state"/>;
    case 'pkScore': return <PKCell row={row} onOpen={handler.current.pk} part="score"/>;
    case 'pkWins': {
      const summary=row.pk?.summary;
      return summary?`${summary.wins} / ${summary.losses} / ${summary.draws}`:'—';
    }
    default: {
      const value=COLUMNS[id].value(row,{hour,top});
      if(value==null)return <span className="workbench-unknown">—</span>;
      if(id==='hourRank'||id==='topRank')return <strong className={`rank rank-${value}`}>{number(value)}</strong>;
      if(id==='pkRate')return `${(value*100).toFixed(1)}%`;
      if(id==='onlineChange'||id==='onlineRate'){
        const change=onlineChange(row);
        return <span title={`同场次相隔 ${Math.round(change.seconds)} 秒 · 取样于 ${dateTime(row.online_compared_at)}`}>
          {signedMetric(value,id==='onlineRate'?1:0)}{id==='onlineRate'?'%':''}</span>;
      }
      if(id==='likeSpeed'||id==='entrySpeed'){
        const seconds=id==='likeSpeed'?recentLikeRate(row).seconds:row.workbench_metrics.monitor_seconds;
        return <span title={`有效观测 ${Math.round(seconds)} 秒`}>{rateText(value)}</span>;
      }
      if(id==='duration')return <span title={`已观测 ${number(Math.round(value))} 秒`}>{Math.floor(value/3600)?`${Math.floor(value/3600)} 小时 `:''}{Math.floor(value%3600/60)} 分</span>;
      const full=cellText(id==='average'?Math.round(value):value);
      const stamp=id==='followers'||id==='followerChange'?row.workbench_metrics?.followers_at:null;
      return <span className="workbench-number" title={stamp?`${full} · 快照 ${dateTime(stamp)}`:full}>
        {Math.abs(value)>=10000?compact(value):full}
        {stamp&&id==='followers'&&<small>最近快照</small>}
      </span>;
    }
  }
}

const MonitorRow=memo(function MonitorRow({row,plan,showAll,hour,top,epoch,chartChecked,selected,bulk,manual,busy,handler,api,guest,library,notify}) {
  const {primary:columns,additional}=plan;
  const [exception,setException]=useState(null);
  const expanded=exception?.all===showAll?exception.value:showAll;
  const metric=id=><MetricCell {...{id,row,hour,top,epoch,handler,api,guest,busy}}/>;
  const tags=tagsFor(row);
  const identityInfo=[row.group_name,...tags,row.note].filter(Boolean).join(' · ');
  const liveDays=row.workbench_metrics?.month_live_days;
  return <><tr data-streamer-id={row.id} className={row.enabled?'':'paused-row'}
    onDragOver={event=>{if(manual&&event.dataTransfer.types.includes('monitor/streamer'))event.preventDefault();}}
    onDrop={event=>{const source=event.dataTransfer.getData('monitor/streamer');if(source&&manual){event.preventDefault();handler.current.reorder(source,row.id);}}}>
    <th className="workbench-identity" scope="row">
      <div className="workbench-identity-line">
        {bulk&&<input type="checkbox" className="batch-check" checked={selected} onChange={()=>handler.current.select(row.id)} aria-label={`批量选择${row.nickname}`}/>}
        {manual&&<button type="button" className="drag-handle" draggable aria-label={`拖动排序${row.nickname}`}
          title="拖动排序或按 Alt 与方向键"
          onDragStart={event=>{event.dataTransfer.setData('monitor/streamer',row.id);event.dataTransfer.effectAllowed='move';}}
          onKeyDown={event=>{if(event.altKey&&['ArrowUp','ArrowDown'].includes(event.key)){event.preventDefault();handler.current.moveRow(row.id,event.key==='ArrowUp'?-1:1);}}}>
          <Icon name="grip-vertical"/>
        </button>}
        <input type="checkbox" checked={chartChecked} aria-label={`对比${row.nickname}`} title="在趋势图中显示" onChange={()=>handler.current.chart(row.id)}/>
        <button type="button" className="streamer-link" onClick={()=>handler.current.open(row.id)} title={row.nickname}>
          <Avatar src={row.avatar} name={row.nickname} small/><strong>{row.nickname}</strong>
        </button>
        <button type="button" className={`icon-button favorite-anchor${row.favorite?' active':''}`} disabled={busy} aria-pressed={Boolean(row.favorite)}
          aria-label={`${row.favorite?'取消收藏':'收藏'}${row.nickname}`} onClick={()=>handler.current.favorite(row)}>
          <Icon name={row.favorite?'star-fill':'star'}/>
        </button>
      </div>
      <div className="workbench-identity-meta">
        <ChatShortcut {...{row,busy,handler,api,notify}}/>
        <EntryShortcut {...{row,busy,handler,api,notify}}/>
        {row.entry_enabled&&<button type="button" className="chat-shortcut" aria-haspopup="dialog"
          title="查看该主播的扩展用户画像" aria-label={`查看${row.nickname}的扩展用户画像`}
          onClick={()=>handler.current.profile(row.id)}><Icon name="people"/>画像</button>}
        <button type="button" className="live-calendar-button" aria-haspopup="dialog" title="查看本月直播日期"
          aria-label={`查看${row.nickname}的本月直播日期`} onClick={()=>handler.current.calendar(row.id)}>
          <Icon name="calendar3"/><span className="calendar-month">本月</span>{liveDays==null?'—':`${liveDays} 天`}
        </button>
        {additional.length>0&&<button className="metric-toggle" type="button" aria-expanded={expanded}
          title={additional.map(id=>COLUMNS[id].label).join(' · ')}
          aria-label={`${expanded?'收起':'展开'}${row.nickname}的其余指标`}
          onClick={()=>setException({all:showAll,value:!expanded})}>{expanded?'收起':`+${additional.length} 项`} <Icon name={expanded?'chevron-up':'chevron-down'}/></button>}
        {identityInfo&&<small className="workbench-identity-info" title={identityInfo}>{identityInfo}</small>}
      </div>
    </th>
    {columns.map(id=><td key={id} data-column={id}>{metric(id)}</td>)}
    <td className="workbench-row-actions"><div className="row-actions">
      <FansLibraryShortcut compact row={row} library={library} onError={notify}/>
      <button className="icon-button" aria-label={`管理${row.nickname}`} title="分组、标签和备注" onClick={()=>handler.current.edit(row.id)}><Icon name="pencil-square"/></button>
      <button className="icon-button" disabled={busy} aria-label={`${row.enabled?'暂停':'恢复'}${row.nickname}监控`} title={row.enabled?'暂停监控':'恢复监控'}
        onClick={()=>handler.current.change(row)}><Icon name={row.enabled?'pause':'play'}/></button>
      <button className="icon-button remove-button" disabled={busy} title="移出监控" aria-label={`移出${row.nickname}`} onClick={()=>handler.current.change(row,true)}><Icon name="x"/></button>
    </div></td>
  </tr>
    {additional.length>0&&expanded&&<tr className="metric-tray">
      <td colSpan={columns.length+2}>
        <dl aria-label={`${row.nickname}补充指标`}>{additional.map(id=>
          <div key={id} data-column={id}>
            <dt>{COLUMNS[id].label}</dt>
            <dd>{metric(id)}</dd>
          </div>)}</dl>
      </td>
    </tr>}
  </>;
});

export function MonitorGrid({rows,groups,layout,update,ranks,chartIds,epoch,handler,busy,api,guest,library,notify,onGroups,onColumns,onAdd,ordering}) {
  const [bulk,setBulk]=useState(false),[selected,setSelected]=useState([]),[targetGroup,setTargetGroup]=useState(''),[batchBusy,setBatchBusy]=useState(false);
  const {filters}=layout;
  const query=useDeferredValue(filters.query);
  const valuation=useValuation();
  const sortValuation=filters.sort==='incomeBeforeTax'||filters.sort==='incomeAfterTax'?valuation:undefined;
  const baseScope=useMemo(()=>workbenchRows(rows,{...filters,query,status:'all'},ranks,sortValuation),[rows,filters,query,ranks,sortValuation]);
  const visible=useMemo(()=>filters.status==='all'?baseScope:baseScope.filter(row=>matchesStatus(row,filters.status)),[baseScope,filters.status]);
  const grid=useRef(null);
  const [available,setAvailable]=useState(0);
  const [foldExtras,setFoldExtras]=useState(true);
  const shortcuts=useMemo(()=>[['all','全部'],['live','直播中'],['pk','PK 中'],['favorite','收藏'],['attention','需处理']].map(([key,label])=>
    [key,label,key==='all'?baseScope.length:baseScope.filter(row=>matchesStatus(row,key)).length]),[baseScope]);
  const {order,columns:enabled,widths}=layout;
  const plan=useMemo(()=>fitMetrics({order,columns:enabled,widths,filters:{sort:filters.sort}},available,bulk),
    [order,enabled,widths,filters.sort,available,bulk]);
  const {primary:columns,additional,sizes,actions}=plan;
  const tracks=[sizes.identity,...columns.map(key=>sizes[key])].map(value=>`minmax(0,${value}fr)`).join(' ');
  const chosen=useMemo(()=>new Set(chartIds),[chartIds]);
  const allowed=useMemo(()=>new Set(rows.map(row=>row.id)),[rows]);
  const ids=selected.filter(id=>allowed.has(id));
  const active=useMemo(()=>new Set(ids),[ids.join(',')]);
  const selection=useRef(null);
  selection.current=id=>setSelected(old=>old.includes(id)?old.filter(key=>key!==id):[...old,id]);
  handler.current.select=id=>selection.current(id);

  const filter=(key,value)=>update(old=>({filters:{...old.filters,[key]:value}}));
  const sort=(key)=>update(old=>({filters:{...old.filters,sort:key,
    direction:old.filters.sort===key?(old.filters.direction==='asc'?'desc':'asc'):(['identity','status','hourRank','topRank'].includes(key)?'asc':'desc')}}));
  const resize=(key,value)=>update(old=>({widths:{...old.widths,[key]:value}}));
  const height=layout.heights.monitor;
  const folded=layout.collapsed.monitor;
  useLayoutEffect(()=>{
    const node=grid.current;
    if(!node)return;
    const measure=()=>setAvailable(node.clientWidth);
    measure();
    const observer=new ResizeObserver(measure);
    observer.observe(node);
    return ()=>observer.disconnect();
  },[folded]);
  const manual=layout.filters.sort==='manual'&&!ordering;
  const sortValue=filters.sort;
  async function batch(action){
    setBatchBusy(true);
    try{await api('/api/streamers/batch','POST',{action,ids,group_name:targetGroup});notify('批量操作已保存');}
    catch(error){notify(error.message);}finally{setBatchBusy(false);}
  }
  const header=(key,label,sortable)=>{
    const fixed=key==='identity';
    return <th key={key} data-column={key} className={fixed?'workbench-identity':''}
      aria-sort={filters.sort===key?(filters.direction==='asc'?'ascending':'descending'):undefined}
      onDragOver={event=>{if(!fixed&&event.dataTransfer.types.includes('monitor/column'))event.preventDefault();}}
      onDrop={event=>{const from=event.dataTransfer.getData('monitor/column');if(from&&!fixed){event.preventDefault();update(old=>({order:moveItem(old.order,from,key)}));}}}>
      <div className="workbench-th">
        {!fixed&&<button type="button" className="column-drag" draggable title="拖动调整列顺序" aria-label={`拖动${label}列`}
          onDragStart={event=>{event.dataTransfer.setData('monitor/column',key);event.dataTransfer.effectAllowed='move';}}><Icon name="grip-vertical"/></button>}
        {sortable?<button type="button" className="column-sort" onClick={()=>sort(key)}>{label}{filters.sort===key&&<Icon name={filters.direction==='asc'?'caret-up-fill':'caret-down-fill'}/>}</button>:<span>{label}</span>}
      </div>
      <ResizeGrip label={`调整${label}列宽`} axis="x" subtle value={width(layout,key)} min={fixed?184:62} max={420} onChange={value=>resize(key,value)}/>
    </th>;
  };

  return <section className="panel workbench-panel workbench-monitor" aria-label="监控列表">
    <div className="monitor-head">
      <h1>监控主播</h1>
      {!folded&&<div className="desk-tabs quick-filter" role="group" aria-label="快速筛选">
        {shortcuts.map(([key,label,count])=><button key={key} type="button" aria-pressed={filters.status===key}
          onClick={()=>filter('status',key)}>{label} <b>{count}</b></button>)}
      </div>}
      <button className="primary add-button" onClick={onAdd}><Icon name="plus-lg"/> 添加主播</button>
      <button className="monitor-collapse icon-button" title={folded?'展开列表':'折叠列表'} aria-label={folded?'展开列表':'折叠列表'} aria-expanded={!folded} onClick={()=>update(old=>({collapsed:{...old.collapsed,monitor:!folded}}))}><Icon name={folded?'chevron-down':'chevron-up'}/></button>
    </div>
    {!folded&&<>
      <div className="workbench-filters monitor-toolbar">
        <label className="monitor-search"><Icon name="search"/><input type="search" aria-label="搜索监控主播" placeholder="搜索主播 / 备注 / 标签" maxLength={240} value={filters.query} onChange={event=>filter('query',event.target.value)}/></label>
        <select aria-label="监控分组" value={filters.group} onChange={event=>filter('group',event.target.value)}>
          <option value="">全部分组</option><option value="ungrouped">未分组</option>
          {filters.group.startsWith('group:')&&!groups.includes(filters.group.slice(6))&&<option value={filters.group}>{filters.group.slice(6)}</option>}
          {groups.map(name=><option key={name} value={`group:${name}`}>{name}</option>)}
        </select>
        <select aria-label="监控状态筛选" value={filters.status} onChange={event=>filter('status',event.target.value)}>
          {Object.entries(STATUS_FILTERS).map(([key,label])=><option key={key} value={key}>{label}</option>)}
        </select>
        <select aria-label="监控排序" value={sortValue==='manual'?'manual':`${sortValue}:${filters.direction}`} onChange={event=>{
          const [value,direction]=event.target.value.split(':');update(old=>({filters:{...old.filters,sort:value,direction:direction||'desc'}}));
        }}>
          <option value="manual">自定义顺序</option><option value="identity:asc">主播名称 ↑</option><option value="identity:desc">主播名称 ↓</option>
          {Object.entries(COLUMNS).filter(([,col])=>col.value).map(([key,col])=><optgroup key={key} label={col.label}>
            <option value={`${key}:asc`}>{col.label} ↑</option><option value={`${key}:desc`}>{col.label} ↓</option>
          </optgroup>)}
        </select>
        <div className="monitor-tools">
          <button className="text-button" onClick={()=>handler.current.chat('')}><Icon name="chat-square-text"/> 弹幕看板</button>
          <button className="text-button" onClick={()=>handler.current.pk(null)}><Icon name="lightning-charge"/> PK 记录</button>
          <button className="text-button" onClick={onGroups}><Icon name="folder"/> 分组管理</button>
          <button className="text-button" onClick={onColumns}><Icon name="columns-gap"/> 自定义列</button>
          <button className="text-button" aria-pressed={bulk} onClick={()=>setBulk(value=>!value)}>{bulk?'完成批量管理':'批量管理'}</button>
        </div>
      </div>
      {(additional.length>0||filters.status!=='all'||filters.group||filters.query)&&<div className="scope-info">
        <span>显示 {visible.length} / {rows.length} 位</span>
        {(filters.status!=='all'||filters.group||filters.query)&&<button className="text-button" onClick={()=>update(old=>({filters:{...old.filters,status:'all',group:'',query:''}}))}>清除筛选</button>}
        {additional.length>0&&<button className="text-button extra-rows" aria-expanded={!foldExtras} onClick={()=>setFoldExtras(old=>!old)}>
          <Icon name={foldExtras?'arrows-expand':'arrows-collapse'}/> {foldExtras?'展开':'收起'}补充指标 · {additional.length}
        </button>}
      </div>}
      {bulk&&<div className="workbench-filters batch-toolbar">
        <button className="text-button" onClick={()=>setSelected(visible.map(row=>row.id))}>选择当前列表</button>
        <button className="text-button" onClick={()=>setSelected(EMPTY)}>清空选择</button><small>已选 {ids.length} 位</small>
        <button className="secondary" disabled={!ids.length||batchBusy} onClick={()=>batch('pause')}>暂停所选</button>
        <button className="secondary" disabled={!ids.length||batchBusy} onClick={()=>batch('resume')}>恢复所选</button>
        <select aria-label="所选主播分组名称" value={targetGroup} onChange={event=>setTargetGroup(event.target.value)}>
          <option value="">未分组</option>{groups.map(name=><option key={name}>{name}</option>)}
        </select>
        <button className="secondary" disabled={!ids.length||batchBusy} onClick={()=>batch('group')}>保存分组</button>
      </div>}
      <div ref={grid} className="workbench-table-scroll monitor-scroll" tabIndex={0} aria-label="监控列表滚动区" style={height?{height,maxHeight:height}:undefined}>
        <table className="monitor-table workbench-table" style={{'--tracks':`${tracks} ${actions}px`}} data-many={visible.length>=50}>
          <thead><tr>{header('identity','主播',true)}{columns.map(key=>header(key,COLUMNS[key].label,Boolean(COLUMNS[key].value)))}<th scope="col">操作</th></tr></thead>
          <tbody>{available>0&&visible.map(row=>{
            const rank=rowRanks(row,ranks);
            return <MonitorRow key={row.id} row={row} plan={plan} showAll={!foldExtras} hour={rank.hour} top={rank.top} epoch={epoch} chartChecked={chosen.has(row.id)}
              selected={active.has(row.id)} bulk={bulk} manual={manual} busy={busy.has(row.id)} handler={handler} api={api} guest={guest} library={library} notify={notify}/>;
          })}</tbody>
        </table>
        {!visible.length&&<div className="workbench-empty desk-empty">{rows.length?<><Icon name="search"/><strong>没有符合筛选的主播</strong><span>试试清除筛选，或换一个关键词。</span></>:<><Icon name="broadcast"/><strong>从一个直播间开始</strong><span>粘贴直播间链接，或从实时双榜添加主播。</span><button className="secondary" onClick={onAdd}>添加第一个主播</button></>}</div>}
      </div>
      <ResizeGrip label="调整监控列表高度" min={164} max={1180} measure={element=>Math.round(element.previousElementSibling.clientHeight)}
        onChange={value=>update(old=>({heights:{...old.heights,monitor:value}}))}/>
    </>}
  </section>;
}
