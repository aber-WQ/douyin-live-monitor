import React, {
  Suspense,
  lazy,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {StreamerDrawer} from './StreamerDrawer.jsx';
import { CollectionDialog, MessageFreshness } from './MonitoringTools.jsx';
import {WorkbenchTrends} from './WorkbenchTrends.jsx';
import {Modal} from './Dialog.jsx';
import {Navigation,WorkspaceStatus} from './Navigation.jsx';
import {moveItem} from './monitoring.mjs';
import {useSavedFlag} from './WorkflowTools.jsx';
import {useFansLibrary} from './FansLibrary.jsx';
import {useMonitorConnection} from "./useMonitorConnection.jsx";
import {GuestAccessDialog} from './GuestAccess.jsx';
import {PKPanel} from './PKPanel.jsx';
import {ChatBoard} from './ChatBoard.jsx';
import {EntryBoard,ProfileBoard} from './EntryBoard.jsx';
import {LiveCheck} from './LiveCheck.jsx';
import {ValuationProvider,ValuationDialog} from './Valuation.jsx';
import {MonitorGrid} from './MonitorGrid.jsx';
import {LiveCalendar} from './LiveCalendar.jsx';
import {RankBoards} from './RankBoards.jsx';
import {ColumnDialog,GroupsDialog,OrganizationDialog,useWorkbenchLayout} from './WorkbenchPreferences.jsx';
import {watchedRanks} from './workbench.mjs';
import './workbench.css';

import {Avatar,Icon} from './MonitorValues.jsx';
import {Watch} from './Watch.jsx';

import {ReportPanel,InterruptionDialog} from './Reports.jsx';
import {DiagnosticsDialog} from './CollectorStatus.jsx';
const UpdateDialog=lazy(()=>import('./UpdateDialog.jsx').then(m=>({default:m.UpdateDialog})));
const BackupDialog=lazy(()=>import('./SystemTools.jsx').then(m=>({default:m.BackupDialog})));
const FansQueryPanel=lazy(()=>import('./FansQuery.jsx').then(m=>({default:m.FansQueryPanel})));
const FanClubRank=lazy(()=>import('./FanClubRank.jsx').then(m=>({default:m.FanClubRank})));
const MonitorHealth=lazy(()=>import('./MonitorHealth.jsx').then(m=>({default:m.MonitorHealth})));
const RankTrendDialog=lazy(()=>import('./RankTrendDialog.jsx').then(m=>({default:m.RankTrendDialog})));
const StreamAnalysis=lazy(()=>import('./StreamAnalysis.jsx').then(m=>({default:m.StreamAnalysis})));
const Comparison=lazy(()=>import('./Comparison.jsx').then(m=>({default:m.Comparison})));

const EMPTY=[];
const LoadingNote=<p className="lazy-loading" role="status">正在加载模块…</p>;

export function App() {
  const [watchOpen,setWatchOpen]=useState(false);
  const [watchUnread,setWatchUnread]=useState(0);
  const [confirmState,setConfirmState]=useState(null);
  const [layoutOpen,setLayoutOpen]=useState(false),[groupsOpen,setGroupsOpen]=useState(false),[editId,setEditId]=useState(null);
  const [healthOpen,setHealthOpen]=useState(false),[backupOpen,setBackupOpen]=useState(false);
  const [legacyNoticeHidden,setLegacyNoticeHidden]=useSavedFlag('legacy-notice-hidden',false);
  const {data, api, token,connectionDiagnostics,subscribeDetail,subscribePK,workbenchSettings} = useMonitorConnection();
  const [pkOpen,setPKOpen]=useState(false),[pkId,setPKId]=useState(null);
  const [chatId,setChatId]=useState(null);
  const [chatLookup,setChatLookup]=useState(null);
  const lookupMessages=useCallback((id,scope)=>{
    setChatLookup(scope);
    setChatId(id);
  },[]);
  const [entryId,setEntryId]=useState(null);
  const [profileId,setProfileId]=useState(null);
  const openPK=useCallback(id=>{setPKId(id);setPKOpen(true);},[]);
  const fansLibrary=useFansLibrary(token.current);
  const [fansOpen,setFansOpen]=useState(false);
  const [fanClubRankOpen,setFanClubRankOpen]=useState(false);
  const [calendarId,setCalendarId]=useState(null);
  const [rankTrendsOpen,setRankTrendsOpen]=useState(false);
  const openRankTrends=useCallback(()=>setRankTrendsOpen(true),[]);
  const [sideBoard,setSideBoard]=useState('popularity');
  const [page, setPage] = useState("monitor");
  const [analysisSelection,setAnalysisSelection]=useState({revision:0});
  const openAnalysis=useCallback(initial=>{
    setAnalysisSelection(old=>({initial,revision:old.revision+1}));
    setPage('analysis');
  },[]);
  const [reportId,setReportId]=useState(null);
  const [interruptionsOpen,setInterruptionsOpen]=useState(false);
  const [valuationOpen,setValuationOpen]=useState(false);
  const [collectionOpen, setCollectionOpen] = useState(false);
  const [pendingOrder, setPendingOrder] = useState(null);
  const [ordering, setOrdering] = useState(false);
  const [addOpen, setAddOpen] = useState(false);
  const [loginOpen, setLoginOpen] = useState(false);
  const [guestOpen,setGuestOpen]=useState(false);
  const [guestURL,setGuestURL]=useState('');
  const [logoutBusy, setLogoutBusy] = useState(false);
  const [updateOpen, setUpdateOpen] = useState(false);
  const [diagnosticsOpen, setDiagnosticsOpen] = useState(false);
  const [addText, setAddText] = useState("");
  const [addError, setAddError] = useState("");
  const [adding, setAdding] = useState(false);
  const [busy, setBusy] = useState(new Set());
  const [toast, setToast] = useState("");
  const [drawerId, setDrawerId] = useState(null);
  const trendCache=useRef(new Map());
  const authRef = useRef(null);
  const handler=useRef(null);
  const notify = useCallback((message) => setToast(message), []);
  const {layout,update,reset,customLayout}=useWorkbenchLayout(workbenchSettings,api,notify);
  useEffect(()=>{
    const media=matchMedia('(prefers-color-scheme: dark)');
    const apply=()=>{document.documentElement.dataset.theme=layout.theme==='system'?(media.matches?'dark':'light'):layout.theme||'light';};
    apply();media.addEventListener('change',apply);return()=>media.removeEventListener('change',apply);
  },[layout.theme]);
  const {compact:dense,chartSelection:selected}=layout;
  const setSelected=selection=>update(old=>({chartSelection:typeof selection==='function'?selection(old.chartSelection):selection}));

  useEffect(() => {
    if (!toast) return;
    const timer = setTimeout(() => setToast(""), 4500);
    return () => clearTimeout(timer);
  }, [toast]);
  useEffect(() => {
    if (!data?.auth) return;
    const previous = authRef.current;
    if (data.auth.state === "expired" && previous !== "expired")
      notify("登录已失效，请重新登录以恢复完整礼物监控");
    if (data.auth.state === "valid" && previous === "logging_in") {
      setLoginOpen(false);
      notify("登录成功，正在恢复礼物监控");
    }
    authRef.current = data.auth.state;
  }, [data?.auth?.state, notify]);

  const serverRows = data?.streamers || EMPTY;
  const rows=useMemo(()=>{
    if(!pendingOrder)return serverRows;
    const order=new Map(pendingOrder.map((id,index)=>[id,index]));
    return [...serverRows].sort((a,b)=>(order.get(a.id)??pendingOrder.length)-(order.get(b.id)??pendingOrder.length));
  },[serverRows,pendingOrder]);
  const reorder = async (source, target) => {
    if (ordering || source === target) return;
    const next = moveItem(rows.map(row => row.id), source, target);
    setPendingOrder(next); setOrdering(true);
    try {
      await api('/api/streamers/order', 'PUT', {ids:next});
      notify('主播顺序已保存');
    } catch(e) {setPendingOrder(null); notify(e.message); }
    finally {setOrdering(false);}
  };
  useEffect(()=>{if(pendingOrder&&serverRows.map(r=>r.id).join(',')===pendingOrder.join(','))setPendingOrder(null);},[serverRows,pendingOrder]);
  const currentHour =
    Math.floor((data?.server_time || Date.now() / 1000) / 3600) * 3600;
  const currentRows = useMemo(
    () =>
      rows.map((row) =>
        row.hour_start && row.hour_start !== currentHour
          ? {
              ...row,
              popularity: null,
              supporters: null,
              popularity_display: "",
              supporters_display: "",
              supporters_approx: null,
              supporters_approx_at: null,
              popularity_approx: null,
              popularity_approx_at: null,
              supporters_last_value: null,
              popularity_last_value: null,
              supporters_at: null,
              popularity_value_at: null,
              popularity_delta: null,
              supporters_delta: null,
            }
          : row,
      ),
    [rows, currentHour],
  );
  const eligibleKeys=rows.map(row=>row.id).join(',');
  const chartIds=useMemo(()=>rows.filter(row=>selected===null||selected.includes(row.id)).slice(0,selected===null?8:20).map(row=>row.id),[eligibleKeys,selected]);
  const groups=data?.monitor_groups||EMPTY;
  const boards=data?.boards;
  const ranks=useMemo(()=>watchedRanks(boards),[boards?.popularity,boards?.top100,boards?.popularity_stale,boards?.top100_stale,boards?.popularity_historical,boards?.top100_historical]);
  const editing=currentRows.find(row=>row.id===editId);
  const drawer = currentRows.find((row) => row.id === drawerId);

  const openDrawer=setDrawerId;
  useEffect(()=>{
    if(data&&drawerId&&!drawer)setDrawerId(null);
  },[Boolean(data),drawerId,Boolean(drawer)]);

  const addStreamer = async (event, suppliedUrl) => {
    event?.preventDefault();
    setAddError("");
    setAdding(true);
    try {
      const result = await api("/api/streamers", "POST", {
        url: suppliedUrl || addText,
      });
      setAddOpen(false);
      setAddText("");
      notify(result.already_present ? "已定位到原有主播，保留已有统计" : "已添加普通监控，礼物默认关闭，可在主播行单独开启");
      setSelected(previous=>previous!==null&&previous.length<20?[...new Set([...previous,result.id])]:previous);
    } catch (error) {
      suppliedUrl ? notify(error.message) : setAddError(error.message);
    } finally {
      setAdding(false);
    }
  };
  const runChangeStreamer = async (row, remove = false) => {
    setBusy((previous) => new Set([...previous, row.id]));
    try {
      await api(
        `/api/streamers/${row.id}`,
        remove ? "DELETE" : "PATCH",
        remove ? undefined : { enabled: !row.enabled },
      );
      if (remove && drawerId === row.id) setDrawerId(null);
      notify(
        remove ? "已移出监控" : row.enabled ? "已暂停监控" : "正在恢复监控",
      );
    } catch (error) {
      notify(error.message);
    } finally {
      setBusy(
        (previous) => new Set([...previous].filter((id) => id !== row.id)),
      );
    }
  };
  const changeStreamer = async (row, remove = false) => {
    if (remove) {
      setConfirmState({
        title: '移出监控',
        message: `将「${row.nickname}」移出监控？已采集的历史数据仍按 7 天保留。`,
        confirmLabel: '确认移出',
        danger: true,
        onConfirm: () => runChangeStreamer(row, true),
      });
      return;
    }
    return runChangeStreamer(row, false);
  };
  const requestShutdown = () => {
    setConfirmState({
      title: '退出程序',
      message: '退出后将停止本机数据采集，确定退出？',
      confirmLabel: '确认退出',
      danger: true,
      onConfirm: async () => {
        try {
          await api("/api/shutdown");
          notify("已请求退出，后台正在释放资源，请等待约 30～60 秒再移动或删除程序目录");
        } catch (error) {
          notify(error.message);
        }
      },
    });
  };
  const toggleChart=id=>{
    if(!chartIds.includes(id)&&chartIds.length>=20){notify('最多对比 20 位主播，请先取消一位');return;}
    setSelected(chartIds.includes(id)?chartIds.filter(key=>key!==id):[...chartIds,id]);
  };
  const toggleGift = async (row) => {
    setBusy(previous=>new Set([...previous,row.id]));
    try { await api(`/api/streamers/${row.id}/gift-enabled`,'PATCH',{enabled:!row.gift_enabled}); }
    catch(error){notify(error.message);}
    finally {setBusy(previous=>new Set([...previous].filter(id=>id!==row.id)));}
  };
  const beginLogin = async (newProfile = false) => {
    if (logoutBusy) return;
    try {
      await api(newProfile ? "/api/auth/login/new-profile" : "/api/auth/login");
    } catch (error) {
      notify(error.message);
    }
  };
  const logout = async () => {
    setLogoutBusy(true);
    try {
      await api('/api/auth/logout');
      setLoginOpen(false);
      notify('已退出登录，主播列表和统计已保留');
    } catch (error) {
      notify(error.message);
    } finally {
      setLogoutBusy(false);
    }
  };
  const auth = data?.auth || { state: "checking", message: "正在连接本地服务" };
  const httpSource = data?.http_source || data?.boards?.rank_source || 'guest';
  const accountHTTPWaiting = httpSource === 'account' && auth.state !== 'valid';
  const showGuest=useCallback(url=>{setGuestURL(url);setGuestOpen(true);},[]);
  const openAdd=()=>{setAddError("");setAddOpen(true);};
  const openReport=useCallback(id=>{setReportId(id);setPage('reports');},[]);
  async function toggleFavorite(row){
    setBusy(previous=>new Set([...previous,row.id]));
    try{await api(`/api/streamers/${row.id}/organization`,'PATCH',{favorite:!row.favorite});}
    catch(error){notify(error.message);}finally{setBusy(previous=>new Set([...previous].filter(id=>id!==row.id)));}
  }
  const calendarRow=rows.find(row=>row.id===calendarId);
  handler.current={add:addStreamer,open:openDrawer,edit:setEditId,pk:openPK,chat:setChatId,entry:setEntryId,profile:setProfileId,guest:showGuest,gift:toggleGift,report:openReport,calendar:setCalendarId,
    change:changeStreamer,chart:toggleChart,favorite:toggleFavorite,reorder,
    moveRow:(id,offset)=>{const target=rows[rows.findIndex(row=>row.id===id)+offset];if(target)reorder(id,target.id);}};

  return (
    <ValuationProvider value={data?.valuation}><div className={`app-shell workbench-shell ${dense?'compact':''}`}>
      <Navigation actions={{watch:()=>setWatchOpen(true),compare:()=>setPage('comparison'),chat:()=>setChatId(''),entry:()=>setEntryId(''),profile:()=>setProfileId(''),pk:()=>openPK(null),
          interruptions:()=>setInterruptionsOpen(true),backup:()=>setBackupOpen(true),config:()=>setCollectionOpen(true),update:()=>setUpdateOpen(true),diagnostics:()=>setDiagnosticsOpen(true),
          calendar:()=>rows.length?setCalendarId(rows[0].id):notify('请先添加主播'),trends:openRankTrends}} page={page} setPage={setPage} mode={layout.mode} update={update} setReportId={setReportId}
        fansOpen={fansOpen} setFansOpen={setFansOpen} fanClubRankOpen={fanClubRankOpen} setFanClubRankOpen={setFanClubRankOpen}
        healthOpen={healthOpen} setHealthOpen={setHealthOpen} guest={data?.guest_access} setGuestOpen={setGuestOpen}
        auth={auth} setLoginOpen={setLoginOpen} unreadWatch={watchUnread}
        activeState={{pkOpen,chatOpen:chatId!==null,entryOpen:entryId!==null,profileOpen:profileId!==null,calendarOpen:Boolean(calendarRow),watchOpen,diagnosticsOpen,backupOpen,updateOpen,interruptionsOpen,collectionOpen}}/>
      <main>
        <WorkspaceStatus layout={layout} total={rows.length} paused={rows.filter(r=>!r.enabled).length} page={page} collection={data?.collection} mode={layout.mode} serverTime={data?.server_time}
          lastDataTime={data?.last_data_at} source={httpSource} disabled={!data} dense={dense} update={update}
          onSource={source=>api('/api/http-source','PUT',{source}).catch(error=>notify(error.message))}
          onValuation={()=>setValuationOpen(true)} onCollection={()=>setCollectionOpen(true)}/>
        {!!data?.accounting?.unresolved_streamers&&<div className="notice error">{data.accounting.unresolved_streamers} 位主播存在待核数据，相关收入估算已暂停；保留的原记录值不代表已核实收入，详情可查看待核说明。</div>}
        {(auth.state === "expired" || accountHTTPWaiting) && (
          <div className="notice warning">
            <Icon name="exclamation-circle" />
            <span>{accountHTTPWaiting ? '账号 HTTP 等待有效登录。榜单、开播检测和主播资料可能暂时停更。' : '登录已失效，礼物统计可能中断。'}</span>
            <div className="notice-actions">
              {accountHTTPWaiting && (
                <button type="button" onClick={() => api('/api/http-source','PUT',{source:'guest'}).then(()=>notify('已切换为游客 HTTP 数据源')).catch(error=>notify(error.message))}>
                  切换为游客
                </button>
              )}
              <button type="button" onClick={() => setLoginOpen(true)}>
                {auth.state === 'expired' ? '重新登录' : '查看登录'} <Icon name="arrow-right" />
              </button>
            </div>
          </div>
        )}
        {data?.collection?.duplicate_rows > 0 && <div className="collection-recovery">检测到 {data.collection.duplicate_rows} 条同主播重复记录，已阻止重复采集；原历史记录保留，可在列表中查看后自行保留一条。</div>}
        {data?.accounting?.legacy_through_day&&!legacyNoticeHidden&&<div className="notice warning" role="status"><span>旧算法历史截至 {data.accounting.legacy_through_day}（含当日）需核对。原记录保留，相关期间不作为准确收入；新场次按修正计数。</span><button className="text-button" onClick={()=>setLegacyNoticeHidden(true)}>隐藏此提示</button></div>}
        {page==='comparison'?<Suspense fallback={LoadingNote}><Comparison rows={rows} api={api}/></Suspense>:page==='analysis'?<Suspense fallback={LoadingNote}><StreamAnalysis key={analysisSelection.revision} rows={rows} initial={analysisSelection.initial}/></Suspense>:
          page==='reports'?<ReportPanel rows={rows} selectedId={reportId} onSelect={setReportId} api={api} Modal={Modal}/>:<div style={layout.sideWidth?{'--panel-width':layout.sideWidth+'px'}:{}} className={`live-desk mode-${layout.mode}${layout.collapsed.monitor?' list-folded':''}`}>
          {layout.mode!=='boards'&&<div className={layout.mode==='focus'?'focus-monitor':''}>
            <MonitorGrid rows={currentRows} groups={groups} layout={layout} update={update} ranks={ranks} chartIds={chartIds} epoch={data?.client_connection_epoch}
              handler={handler} busy={busy} ordering={ordering} api={api} guest={data?.guest_access} library={fansLibrary} notify={notify}
              onGroups={()=>setGroupsOpen(true)} onColumns={()=>setLayoutOpen(true)} onAdd={openAdd}/>
          </div>}
          {layout.mode!=='focus'&&<aside className="desk-tools" aria-label="趋势与榜单">
            {layout.mode==='combined'&&layout.side!=='ranking'&&<WorkbenchTrends layout={layout} update={update} customLayout={customLayout} page={page} chartIds={chartIds}
              currentRows={currentRows} openDrawer={openDrawer} epoch={data?.client_connection_epoch} cache={trendCache.current}/>}
            {(layout.mode==='boards'||(layout.mode==='combined'&&layout.side!=='trends'))&&<RankBoards data={data?.boards} rows={rows} layout={layout} update={update} epoch={data?.client_connection_epoch}
              pane={layout.mode==='combined'?sideBoard:null} onPane={setSideBoard} now={data?.server_time}
              suppressAuthError={accountHTTPWaiting&&layout.mode==='combined'}
              handler={handler} adding={adding} library={fansLibrary} notify={notify} onTrends={openRankTrends}/>}
          </aside>}
        </div>}
        <footer className="footer">
          {legacyNoticeHidden&&data?.accounting?.legacy_through_day&&<button className="text-button" onClick={()=>setLegacyNoticeHidden(false)}>显示历史提示</button>}
          <span>
            <Icon name="clock-history" /> 明细保留 7 个自然日，日汇总长期保留
          </span>
          <div className="footer-actions"><span className="muted">v{__APP_VERSION__}</span><button type="button" onClick={requestShutdown}>
            <Icon name="power" /> 退出程序
          </button></div>
        </footer>
      </main>
      <Watch {...{rows:currentRows,ranks,data,api,notify,Modal}} open={watchOpen} close={()=>setWatchOpen(false)} onUnreadChange={setWatchUnread}/>
      {guestOpen&&<GuestAccessDialog Modal={Modal} api={api} state={data?.guest_access} initialUrl={guestURL} runUrl={rows.find(r=>r.id===data?.guest_access?.target_id)?.url||''} onClose={()=>setGuestOpen(false)}/>}
      {fansOpen&&<Modal title="灯牌查询" icon="gem" closeText className="fans-query-dialog" onClose={()=>setFansOpen(false)}><Suspense fallback={LoadingNote}><FansQueryPanel appToken={token.current} library={fansLibrary}/></Suspense></Modal>}
      {fanClubRankOpen&&<Modal title="粉丝团点亮排行" icon="gem" closeText className="fan-club-rank-dialog" onClose={()=>setFanClubRankOpen(false)}>
        <Suspense fallback={LoadingNote}><FanClubRank key={`${auth.generation}:${auth.state}`} api={api} signedIn={auth.state==='valid'} onLogin={()=>setLoginOpen(true)}/></Suspense>
      </Modal>}
      {calendarRow&&<Modal title="本月直播日期" icon="calendar3" className="live-calendar-dialog" onClose={()=>setCalendarId(null)}>
        <select aria-label="日历主播" value={calendarId} onChange={e=>setCalendarId(e.target.value)}>{rows.map(r=><option value={r.id} key={r.id}>{r.nickname}</option>)}</select><LiveCalendar key={calendarRow.id} id={calendarRow.id}
          monthRevision={`${calendarRow.workbench_metrics?.live_month}:${calendarRow.workbench_metrics?.month_live_days}`}/>
      </Modal>}
      {rankTrendsOpen&&<Suspense fallback={null}><RankTrendDialog Modal={Modal} boards={data?.boards} onClose={()=>setRankTrendsOpen(false)}/></Suspense>}
      {layoutOpen&&<ColumnDialog Modal={Modal} layout={layout} update={update} reset={reset} onClose={()=>setLayoutOpen(false)}/>}
      {groupsOpen&&<GroupsDialog Modal={Modal} groups={groups} api={api} onClose={()=>setGroupsOpen(false)} onChanged={(action,name,replacement)=>{
        if(action!=='create')update(old=>old.filters.group===`group:${name}`?{filters:{...old.filters,group:action==='rename'?`group:${replacement}`:''}}:{});
      }}/>}
      {editing&&<OrganizationDialog Modal={Modal} key={editing.id} row={editing} groups={groups} api={api} notify={notify} onClose={()=>setEditId(null)}>
        <LiveCheck row={editing} now={data?.server_time||Date.now()/1000} api={api} guest={data?.guest_access} onGuestVerify={showGuest}/>
        <MessageFreshness row={editing} api={api}/>
      </OrganizationDialog>}
      {valuationOpen&&<ValuationDialog Modal={Modal} api={api} onClose={()=>setValuationOpen(false)} onSaved={()=>notify('金额折算设置已保存，正在更新展示')}/>}
      {backupOpen&&<Suspense fallback={null}><BackupDialog Modal={Modal} api={api} appToken={token.current} onClose={()=>setBackupOpen(false)}/></Suspense>}
      {updateOpen && <Suspense fallback={null}><UpdateDialog Modal={Modal} onClose={() => setUpdateOpen(false)} appToken={token.current} /></Suspense>}
      {interruptionsOpen && <InterruptionDialog Modal={Modal} onClose={()=>setInterruptionsOpen(false)}/>}
      {collectionOpen && <CollectionDialog Modal={Modal} settings={data?.collection} api={api} onClose={() => setCollectionOpen(false)} onSaved={notify} />}
      {chatId!==null&&<ChatBoard Modal={Modal} rows={rows} initialId={chatId} lookup={chatLookup} api={api} notify={notify} onResume={r=>runChangeStreamer(r,false)} onClose={()=>{setChatId(null);setChatLookup(null);}}/>}
      {entryId!==null&&<EntryBoard Modal={Modal} rows={rows} initialId={entryId} lookup={lookupMessages} api={api} notify={notify} onResume={r=>runChangeStreamer(r,false)} onClose={()=>setEntryId(null)}/>}
      {profileId!==null&&<ProfileBoard Modal={Modal} rows={rows} initialId={profileId} lookup={lookupMessages} api={api} notify={notify} onResume={r=>runChangeStreamer(r,false)} onClose={()=>setProfileId(null)}/>}
      {pkOpen&&<PKPanel Modal={Modal} Avatar={Avatar} api={api} rows={rows} initialId={pkId} detail={data?.pk_detail} subscribePK={subscribePK}
        onAnalysis={round=>{setPKOpen(false);openAnalysis({id:round.streamer_id||pkId,room:round.room_id,battle:round.battle_id});}}
        onClose={()=>setPKOpen(false)}/>}
      {diagnosticsOpen && <DiagnosticsDialog Modal={Modal} connectionDiagnostics={connectionDiagnostics} onClose={() => setDiagnosticsOpen(false)} />}
      {healthOpen&&<Suspense fallback={null}><MonitorHealth Modal={Modal} api={api} onClose={()=>setHealthOpen(false)}
        onGuest={()=>{setHealthOpen(false);setGuestOpen(true);}}
        onDiagnostics={()=>{setHealthOpen(false);setDiagnosticsOpen(true);}}/></Suspense>}
      {confirmState&&<Modal title={confirmState.title} icon={confirmState.danger?'exclamation-triangle':'question-circle'} className="confirm-modal" onClose={()=>setConfirmState(null)}>
        <p className="confirm-message">{confirmState.message}</p>
        <div className="modal-actions">
          <button type="button" className="secondary" data-initial-focus onClick={()=>setConfirmState(null)}>取消</button>
          <button type="button" className={confirmState.danger?'primary danger-button':'primary'} onClick={()=>{
            const task=confirmState.onConfirm;
            setConfirmState(null);
            task?.();
          }}>{confirmState.confirmLabel||'确认'}</button>
        </div>
      </Modal>}
      {addOpen && (
        <Modal title="添加主播" onClose={() => !adding && setAddOpen(false)}>
          <form onSubmit={addStreamer}>
            <label htmlFor="streamer-url">直播间链接、分享口令或房间号</label>
            <textarea
              id="streamer-url"
              data-initial-focus
              value={addText}
              onChange={(e) => setAddText(e.target.value)}
              placeholder="粘贴从抖音复制的直播分享链接"
              rows={4}
              disabled={adding}
              required
            />
            {addError && (
              <p className="form-error" role="alert">
                {addError}
              </p>
            )}
            <p className="form-hint">
              添加后自动检测开播，未开播时等待。礼物默认关闭，登录后可在主播行单独开启。
            </p>
            <div className="modal-actions">
              <button
                type="button"
                className="secondary"
                onClick={() => setAddOpen(false)}
                disabled={adding}
              >
                取消
              </button>
              <button className="primary" disabled={adding || !addText.trim()}>
                {adding ? (
                  <>
                    <span className="spinner" /> 正在读取直播间
                  </>
                ) : (
                  "添加并开始监控"
                )}
              </button>
            </div>
          </form>
        </Modal>
      )}
      {loginOpen && (
        <Modal title="抖音登录" onClose={() => setLoginOpen(false)}>
          <div className={`login-state ${auth.state}`}>
            <Icon
              name={
                auth.state === "valid"
                  ? "check-circle"
                  : auth.state === "logging_in"
                    ? "qr-code-scan"
                    : "person-circle"
              }
            />
            <strong>{auth.message}</strong>
          </div>
          <p className="login-copy">
            点击下方按钮后，会打开本程序的抖音登录窗口。由你完成扫码或验证，登录成功后自动恢复礼物监控。
            {auth.state === "logging_in" && "如果没有看到窗口，可再次点击下方按钮显示原来的登录窗口。"}
          </p>
          <p className="form-hint">
            登录会话加密保存在这台电脑。换电脑首次使用时重新登录。
            登录正常表示会话有效，礼物统计仅包含平台实际返回的消息。
            更换账号期间会暂停采集，已保存的统计会保留。
            退出登录会停止礼物采集，普通游客监控继续运行，主播列表和统计继续保留。
            {httpSource==='account'&&'账号 HTTP 查询会等待有效登录，可在主界面切换至游客。'}
          </p>
          <div className="modal-actions">
            <button className="secondary" onClick={() => setLoginOpen(false)}>
              关闭
            </button>
            {(auth.has_saved_session || auth.state === 'logging_in') && (
              <button className="secondary" disabled={logoutBusy} onClick={logout}>
                {logoutBusy ? '正在退出登录…' : '退出登录'}
              </button>
            )}
            <button
              className="secondary"
              disabled={logoutBusy || auth.state === "logging_in"}
              onClick={() => beginLogin(true)}
            >
              更换账号
            </button>
            <button
              className="primary"
              disabled={logoutBusy}
              onClick={() => beginLogin(false)}
            >
              {auth.state === "logging_in" ? (
                "显示登录窗口"
              ) : auth.state === "valid" ? (
                "重新登录"
              ) : (
                "打开抖音登录窗口"
              )}
            </button>
          </div>
        </Modal>
      )}
      {drawer&&<StreamerDrawer openChat={setChatId} openEntry={setEntryId} openProfile={setProfileId} key={drawer.id} drawer={drawer} frame={data?.detail}
        epoch={data?.client_connection_epoch} cache={trendCache.current}
        onClose={()=>setDrawerId(null)} diagnostics={()=>setDiagnosticsOpen(true)} login={()=>setLoginOpen(true)}
        {...{auth,api,subscribeDetail,busy,setBusy,notify,openReport,openAnalysis}}/>}
      {toast && (
        <div className="toast" role="status">
          <Icon name="info-circle" />
          {toast}
        </div>
      )}
    </div></ValuationProvider>
  );
}
