import React,{useEffect,useRef,useState} from 'react';
import {GiftOverview,GiftSummary,GiftEventTable,LazyDonorRanking} from './GiftAnalytics.jsx';
import {StreamerFanClub,StreamerHistory,StreamerInsights,StreamerTrend} from './StreamerInsights.jsx';
import {CollectorStatus} from './CollectorStatus.jsx';
import {Avatar,Icon} from './MonitorValues.jsx';
import {useDialogFocus} from './Dialog.jsx';
import {clock} from './formatting.mjs';

// The overview is the first screen. Build the large gift table only on approach,
// or immediately when the user jumps to it. Sorting survives live updates.
const GiftBreakdown=React.memo(function GiftBreakdown({gifts}){
  const shell=useRef(null);
  const [visible,setVisible]=useState(false);
  useEffect(()=>{
    if(visible)return;
    if(!shell.current||typeof IntersectionObserver==='undefined'){setVisible(true);return;}
    const watcher=new IntersectionObserver(entries=>{
      if(entries.some(e=>e.isIntersecting)){setVisible(true);watcher.disconnect();}
    },{rootMargin:'64px 0px'});
    watcher.observe(shell.current);
    return()=>watcher.disconnect();
  },[visible]);
  return visible?<GiftSummary gifts={gifts}/>:<div className="gift-table-placeholder" ref={shell}>礼物分类 · {gifts?.length||0} 种</div>;
});

export function StreamerDrawer({drawer,frame,epoch,auth,api,subscribeDetail,cache,onClose,login,
  busy,setBusy,notify,openReport,openAnalysis,openChat,openEntry,openProfile,diagnostics}){
  const drawerElement=useDialogFocus(true,onClose);
  const giftSection=useRef(null);
  const [donorsOpen,setDonorsOpen]=useState(false);
  // Compare scope and day on this render, so a late frame never flashes stale details.
  const detail=frame?.streamer_id===drawer.id && frame.gift_day===drawer.gift_day &&
    frame.gift_scope===drawer.gift_scope ? frame : null;
  useEffect(()=>{subscribeDetail(drawer.id,donorsOpen);},[drawer.id,donorsOpen,subscribeDetail]);
  useEffect(()=>()=>subscribeDetail(null),[subscribeDetail]);
  return (
    <div
      className="drawer-overlay"
      onMouseDown={(event) =>
        event.target === event.currentTarget && onClose()
      }
    >
      <aside
        ref={drawerElement}
        className="drawer streamer-drawer"
        role="dialog"
        aria-modal="true"
        aria-label={`${drawer.nickname}监控详情`}
      >
        <header className="drawer-heading">
          <div className="board-name">
            <Avatar src={drawer.avatar} name={drawer.nickname} />
            <div>
              <h2>{drawer.nickname}</h2>
              <small className={`room-status ${drawer.status}`}>
                <span className="status-dot" />
                {drawer.status_text}
              </small>
            </div>
          </div>
          <button
            className="icon-button"
            onClick={() => onClose()}
            aria-label="关闭主播详情"
          >
            <Icon name="x-lg" />
          </button>
        </header>
        <div className="drawer-content">
        <nav className="detail-links" aria-label="详情导航">
          {drawer.room_id&&<button onClick={()=>{openAnalysis({id:drawer.id,room:drawer.room_id});onClose();}}>
            <Icon name="graph-up"/> 分析本场
          </button>}
          <button onClick={()=>giftSection.current?.scrollIntoView({block:'start'})}><Icon name="gift"/> 今日礼物</button>
          <button onClick={()=>openChat(drawer.id)}><Icon name="chat-square-text"/> 弹幕看板</button>
          <button onClick={()=>openEntry(drawer.id)}><Icon name="people"/> 进场分析</button>
          <button onClick={()=>openProfile(drawer.id)}><Icon name="person-lines-fill"/> 用户画像</button>
          <button aria-label="查看该主播历史报表" onClick={()=>{openReport(drawer.id);onClose();}}>
            <Icon name="file-earmark-bar-graph"/> 历史报表
          </button>
        </nav>
          <StreamerInsights key={drawer.id} row={drawer} epoch={epoch}/>
          <StreamerFanClub key={`${drawer.id}:${auth.generation}:${auth.state}`} id={drawer.id} api={api}
            signedIn={auth.state==='valid'} onLogin={()=>login()}/>
          <StreamerTrend key={drawer.id} row={drawer} cache={cache}/>
          <StreamerHistory key={drawer.id} row={drawer} api={api}/>
          <div className="detail-section-heading">
            <h3 ref={giftSection}>今日礼物统计</h3>
            <span className="muted">
              {drawer.gifts?.length || 0} 种礼物
            </span>
          </div>
          <p className="form-hint">
            北京时间 {drawer.gift_day}，汇总当前统计范围内当天已入库的礼物。
          </p>
          <CollectorStatus row={drawer} busy={busy.has(drawer.id)} onDiagnostics={() => diagnostics()} onScope={async scope=>{
            setBusy(previous=>new Set([...previous,drawer.id]));
            try{await api(`/api/streamers/${drawer.id}/gift-scope`,'PATCH',{gift_scope:scope});notify('礼物统计范围已更新；未采集的历史礼物不能补回');}
            catch(error){notify(error.message);}
            finally{setBusy(previous=>new Set([...previous].filter(id=>id!==drawer.id)));}
          }} />
          {drawer.gap_since && (
            <div className="notice warning inline">
              采集曾于 {clock(drawer.gap_since)} 中断，期间礼物可能缺失。
            </div>
          )}
          {auth.state !== "valid" && (
            <div className="notice warning inline">
              完整礼物监控需要有效登录会话。
              <button onClick={() => login()}>登录抖音</button>
            </div>
          )}
          <GiftOverview summary={detail?detail.gift_totals:drawer.today_gifts&&{...drawer.today_gifts,gift_types:drawer.gifts?.length}} scope={drawer.gift_scope} />
          <GiftBreakdown gifts={drawer.gifts} />
          {detail?.captured_at&&<p className="form-hint">礼物统计更新于 {clock(detail.captured_at)}</p>}
          <LazyDonorRanking key={drawer.id} streamer={drawer} onToggle={setDonorsOpen} giftTotals={detail?.gift_totals} liveData={detail?detail.top_senders:null}/>
          <div className="detail-section-heading">
            <h3>最近送礼记录</h3>
          <button className="text-button" onClick={()=>drawerElement.current?.scrollTo({top:0})}>回到顶部 <Icon name="arrow-up"/></button>
        </div>
          <p className="form-hint">
            今日最近 30 条，数量为当日新增量，同轮连击合并。等级指送礼时的财富等级。
          </p>
          {!detail?<p className="form-hint">正在读取今日送礼记录…</p>:<GiftEventTable records={detail.recent_gifts} />}
        </div>
      </aside>
    </div>
  );
}
