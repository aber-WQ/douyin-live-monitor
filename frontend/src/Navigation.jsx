import React from 'react';
import {Icon} from './MonitorValues.jsx';
import {guestAccessLabel} from './guest-access.mjs';


import {ServiceConnection} from './ServiceConnection.jsx';

function Destination({icon,label,active,onClick,dialog=false}){
  return <button type="button" className={active?'active':''} aria-current={active&&!dialog?'page':undefined}
      aria-haspopup={dialog?'dialog':undefined} onClick={onClick}>
    <Icon name={icon}/><span>{label}</span>
  </button>;
}

function Settings({layout,dense,update,onValuation,onCollection}){
  const trigger=React.useRef(null);
  const close=()=>{
    trigger.current.parentElement.open=false;
    trigger.current.focus({preventScroll:true});
  };
  return <details className="workspace-settings"
    onBlur={e=>{if(!e.currentTarget.contains(e.relatedTarget))e.currentTarget.open=false;}}
    onKeyDown={e=>{if(e.key==='Escape'){e.preventDefault();close();}}}>
    <summary ref={trigger}><Icon name="sliders"/> 设置 <Icon name="chevron-down"/></summary>
    <div>
      <label>外观 <select aria-label="外观" value={layout.theme||'light'} onChange={e=>update({theme:e.target.value})}>
        <option value="light">浅色</option><option value="dark">深色</option><option value="system">跟随系统</option></select></label>
      <label>右栏宽度 <input type="range" min="330" max="640" step="10" aria-label="右栏宽度" value={layout.sideWidth||390} onChange={e=>update({sideWidth:+e.target.value})}/></label>
      <label><input type="checkbox" checked={dense} onChange={e=>update({compact:e.target.checked})}/> 紧凑显示</label>
      <button onClick={()=>{close();onValuation();}}><Icon name="calculator"/> 金额折算</button>
      <button onClick={()=>{close();onCollection();}}><Icon name="gear"/> 采集设置</button>
    </div>
  </details>;
}

export function WorkspaceStatus({page,total,paused,mode,collection,serverTime,lastDataTime,source,onSource,disabled,...settings}){
  return <div className="workspace-status">
    {page==='monitor'&&mode!=='boards'&&<div className="workspace-counts">
      <select aria-label="右侧面板" value={mode==='focus'?'off':settings.layout.side||'both'}
        onChange={e=>settings.update(e.target.value==='off'?{mode:'focus'}:{mode:'combined',side:e.target.value,collapsed:{...settings.layout.collapsed,charts:false}})}>
        <option value="off">收起右栏</option><option value="both">趋势和榜单</option><option value="trends">仅趋势</option><option value="ranking">仅榜单</option>
      </select>
      <span title={`已添加 ${total} 位 · 暂停 ${paused} 位`}>监控中 <b>{total-paused} / {total}</b></span>
      <span title="礼物采集已用名额 / 保护值"><Icon name="gift"/> 礼物 <b>{collection?.active_rooms??'—'} / {collection?.max_rooms??'—'}</b></span>
    </div>}
    <ServiceConnection serverTime={serverTime} lastDataTime={lastDataTime}/>
    <div className="workspace-controls">
      <label title="用于榜单、开播检测和主播资料。切换来源不会开启礼物采集。">
        <span>HTTP <span>数据源</span></span>
        <select aria-label="HTTP 数据源" disabled={disabled} value={source} onChange={e=>onSource(e.target.value)}>
          <option value="guest">游客</option><option value="account">已授权账号</option>
        </select>
      </label>
      <Settings {...settings}/>
    </div>
  </div>;
}

function Menu({name,icon,items,active}){
  const ref=React.useRef();
  function close(){ref.current.open=false;ref.current.firstElementChild.focus({preventScroll:true});}
  return <details ref={ref} className="nav-menu" onBlur={e=>{if(!e.currentTarget.contains(e.relatedTarget))e.currentTarget.open=false;}}
    onKeyDown={e=>{if(e.key==='Escape'){e.preventDefault();close();}}}>
    <summary className={active?'active':''}><Icon name={icon}/>{name}<Icon name="chevron-down"/></summary>
    <div>{items.map(([label,go])=><button key={label} onClick={()=>{close();go();}}>{label}</button>)}</div>
  </details>;
}

export function Navigation({actions,page,setPage,mode,update,setReportId,fansOpen,setFansOpen,
    fanClubRankOpen,setFanClubRankOpen,healthOpen,setHealthOpen,guest,setGuestOpen,auth,setLoginOpen,
    activeState={},unreadWatch=0}){
  const authLabel = {
    valid: "登录正常",
    missing: "登录抖音",
    checking: "检查登录中",
    expired: "需要重新登录",
    unknown: "登录状态待确认",
    logging_in: "等待完成登录",
  }[auth.state];
  const monitoring=page==='monitor';
  const lastList=React.useRef('combined');
  React.useEffect(()=>{if(mode!=='boards')lastList.current=mode;},[mode]);
  const changeMode=selected=>{
    setPage('monitor');
    if(selected!==mode)update({mode:selected});
  };
  const board=monitoring&&mode==='boards';
  const {pkOpen=false,chatOpen=false,entryOpen=false,profileOpen=false,calendarOpen=false,watchOpen=false,diagnosticsOpen=false,backupOpen=false,updateOpen=false,interruptionsOpen=false,collectionOpen=false}=activeState;
  const systemActive=healthOpen||watchOpen||diagnosticsOpen||backupOpen||updateOpen||interruptionsOpen||collectionOpen;
  return <header className="masthead">
    <button className="brand-home" title="返回主播监控" onClick={()=>changeMode(lastList.current)}>
      <svg viewBox="0 0 36 36" width="34" height="34" aria-hidden="true">
        <defs><linearGradient id="mark" x2="1" y2="1"><stop stopColor="#477aff"/><stop offset="1" stopColor="#2147cf"/></linearGradient></defs>
        <rect width="36" height="36" rx="10" fill="url(#mark)"/>
        <path d="M8 17v4m5-10v14m5-18v22m5-16v10m5-7v4" fill="none" stroke="white" strokeLinecap="round" strokeWidth="3"/>
      </svg><span>抖音直播监控</span>
    </button>
    <nav className="destinations" aria-label="主导航">
      <Destination icon="grid-1x2" label="工作台" active={monitoring&&!board} onClick={()=>changeMode(lastList.current)}/>
      <Menu name="实时榜单" icon="trophy" active={board||fanClubRankOpen} items={[
        ['实时双榜',()=>changeMode('boards')],['小时榜折线图',actions.trends],['点亮排行',()=>setFanClubRankOpen(true)]]}/>
      <Menu name="直播分析" icon="graph-up-arrow" active={page==='analysis'||chatOpen||entryOpen||profileOpen||pkOpen} items={[
        ['单场分析',()=>setPage('analysis')],['弹幕看板',actions.chat],['进场用户等级分析',actions.entry],['扩展用户画像',actions.profile],['PK 记录',actions.pk]]}/>
      <Menu name="数据报表" icon="file-earmark-bar-graph" active={['reports','comparison'].includes(page)||calendarOpen} items={[
        ['主播对比',actions.compare],['统计报表',()=>{setPage('reports');setReportId(null);}],['直播日历',actions.calendar]]}/>
      <Menu name="查询工具" icon="gem" active={fansOpen} items={[['灯牌查询',()=>setFansOpen(true)]]}/>
      <Menu name="系统管理" icon="gear" active={systemActive} items={[
        ['监控健康',()=>setHealthOpen(true)],['监控提醒',actions.watch],['中断记录',actions.interruptions],['采集设置',actions.config],['采集诊断',actions.diagnostics],['备份还原',actions.backup],['软件更新',actions.update]]}/>
    </nav>
    <div className="session-actions">
        <button className={`watch-shortcut${watchOpen?' active':''}`} onClick={actions.watch} title="提醒规则与事件记录" aria-label={unreadWatch>0?`提醒，${unreadWatch} 条未读`:'提醒'}>
          <Icon name="bell"/>提醒{unreadWatch>0&&<span className="watch-badge">{unreadWatch>99?'99+':unreadWatch}</span>}
        </button>
        <button className="guest-state" title={guest?.message||'独立游客访问验证，无需账号登录'} onClick={()=>setGuestOpen(true)}>
          <Icon name="shield-check"/> 游客<span> · {guestAccessLabel(guest?.state)}</span>
        </button>
        <button className={`auth-status ${auth.state}`} title={auth.message} onClick={()=>setLoginOpen(true)}>
          <span className="status-dot"/>{authLabel||'登录状态待确认'}
        </button>
    </div>
  </header>;
}
