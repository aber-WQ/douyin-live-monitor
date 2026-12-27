import React, {useEffect, useState} from 'react';
import {dateTime, number} from './formatting.mjs';
import {guestAccessLabel} from './guest-access.mjs';
import './monitor-health.css';

const states = {normal:'在线正常', offline:'未开播', waiting:'待更新', connection_error:'连接异常',
  limited:'平台限制', verification:'需要人工验证', paused:'已暂停', duplicate:'重复主播'};
const accountStates = {valid:'登录有效', missing:'未登录', expired:'登录失效', logging_in:'登录中', unavailable:'待确认'};
const sources = {full:'完整人气', hour:'小时榜', top:'百强榜', supplement:'主播补充', context:'备用房间资料'};
const rankFailures={manual_verification:'人工验证期间等待',shared_backoff:'本地共享退避',
  guest_verification_required:'平台要求游客验证',room_verification_required:'平台要求账号验证',
  http_401:'平台未授权',http_403:'平台拒绝访问',http_429:'平台限流',period_transition:'正在换小时',
  rank_empty_response:'接口空响应',rank_invalid_response:'接口数据无法识别',
  rank_platform_response:'接口未返回有效榜单',rank_unexpected_redirect:'榜单接口发生跳转',
  network_or_invalid_response:'请求或数据异常',account_http_busy:'等待账号请求预算',
  account_http_unavailable:'等待有效登录',account_http_limited:'账号 HTTP 退避',
  http_source_changed:'来源已变化',anchor_profile_unavailable:'粉丝资料暂不可用',
  fan_club_unavailable:'粉丝团数据暂不可用',fan_club_access_denied:'平台限制粉丝团查询',
  room_response_empty:'接口空响应',room_identity_mismatch:'房间身份不匹配'};
const providers = {guest:'游客 HTTP', account:'账号 HTTP', messages:'消息连接', account_messages:'账号消息',
  guest_ws:'游客消息', gift_ws:'账号礼物消息', guest_http:'游客 HTTP', account_http:'账号 HTTP'};
const jobs = {status:'开播检测',add:'添加主播与身份',context:'榜单房间资料',profile:'主播粉丝资料',fan_club:'粉丝团查询'};
const endpoints = {room_enter:'房间接口',fixed_room:'直播网页',anchor_profile:'主播资料',home:'首页',
  share:'分享链接',reflow:'分享房间',fan_club:'粉丝团接口'};
const freshColumns = [['popularity','人气'],['supporters','助力'],['online','在线'],['pk','PK'],['gift','礼物入库']];
const historyKinds={trends:'10 秒趋势',minute:'分钟聚合',five_minutes:'5 分钟聚合',hour:'小时榜',day:'每日',session:'场次',followers:'粉丝快照',session_senders:'场次去重依据'};
const precision={approx:'约数',exact:'精确',unknown:'未知',lower:'下限'};
const taskNames={traffic:'分钟聚合',trends:'趋势采样',followers:'粉丝资料',heartbeat:'监控心跳',workbench:'工作台指标',pk:'PK 归档','rank history':'小时榜归档','club capture':'点亮排行','room sample':'房间采样','gift health':'礼物诊断','capture events':'监控事件',streamers:'主播读取'};
function MetricCell({room,name,label}){
  const metric=room.metrics?.[name];
  const info=metric?[providers[metric.provider],({global:'小时榜',full:'完整人气',supplement:'房间补充'})[metric.source],metric.exact_at?'最近精确值 '+time(metric.exact_at):null].filter(Boolean).join(' · '):null;
  return <td data-label={label} title={info||(name==='gift'?'最近标准礼物消息 '+time(room.at.gift_message):name==='online'?providers[room.online_source]:undefined)}>
    {time(room.at[name])}
    {metric&&<small className={metric.stale?'health-warning':''}>{metric.stale?'待更新 · ':''}{precision[metric.kind]}</small>}
  </td>;
}
function ScheduleStatus({mode,tasks}){
  const failures=Object.entries(tasks||{}).filter(([,t])=>t.error);
  return <>
    {mode&&<p>榜单线程 · {mode.alive===false?'已停止':mode.alive?'运行中':'待确认'} · 最近发布 {time(mode.published_at)}
      {mode.publish_error&&<strong className="health-warning"> · 发布异常 {mode.publish_error}，等待恢复</strong>}
      {!!mode.failed_cycles&&!mode.publish_error&&<small> · 累计异常 {mode.failed_cycles} 次，已恢复</small>}</p>}
    {failures.map(([key,t])=><p className="health-warning" key={key}>{taskNames[key]||key} · {t.error} · 连续 {t.consecutive} 次 · {time(t.failed_at)}</p>)}
  </>;
}
const time = at => at ? dateTime(at) : '—';
const mib = value => value == null ? '—' : `${(value / 1048576).toFixed(1)} MiB`;
const sum = values => values.reduce((total,value)=>total+value,0);

export function MonitorHealth({Modal, api, onClose, onGuest, onDiagnostics}) {
  const [report,setReport] = useState(null);
  const [error,setError] = useState(false);
  const [search,setSearch] = useState('');
  useEffect(()=>{
    let active = true, pending = false;
    async function refresh(){
      if(document.hidden||pending)return;
      pending=true;
      try{
        const next=await api('/api/monitor-health','GET');
        if(active){setReport(next);setError(false);}
      }catch{if(active)setError(true);}
      finally{pending=false;}
    }
    refresh();
    const timer=setInterval(refresh,10000);
    document.addEventListener('visibilitychange',refresh);
    return ()=>{active=false;clearInterval(timer);document.removeEventListener('visibilitychange',refresh);};
  },[api]);
  const {monitoring:m,guest,account,http,resources,rooms}=report||{};
  const httpProviders = http?.providers;
  const limits=Object.entries(http?.limits||{}).filter(([,limit])=>limit.retry_seconds>0||limit.probe_inflight);
  const keyword=search.trim().toLowerCase();
  const visible=keyword ? rooms?.filter(room=>room.nickname?.toLowerCase().includes(keyword)) : rooms;
  return <Modal title="监控健康中心" icon="activity" className="health-modal" onClose={onClose}>
    <div className="health-content" tabIndex={0} aria-label="监控状态与系统资源">
    {error&&<p className="notice warning" role="status">健康数据暂时无法读取{report?'，以下为上次记录。':'。'}</p>}
    {!report&&!error&&<p className="muted">正在读取后台状态…</p>}
    {report&&<>
      <div className="health-overview">
        <div><span>游客会话</span><strong>{guestAccessLabel(guest.state)}</strong><small title={guest.message}>核验 {time(guest.verified_at)}{guest.retry_after>0?` · 等待 ${guest.retry_after} 秒`:''}</small></div>
        <div><span>账号</span><strong>{accountStates[account.state]||'待确认'}</strong><small>检查 {time(account.last_checked)}</small></div>
        <div><span>普通监控 · 游客连接</span><strong>{m.normal_rooms} 位 · {report.guest_connections} 路</strong></div>
        <div><span>礼物连接 · 名额占用</span><strong>{m.active_rooms} 路 · {m.reserved_rooms}/{m.max_rooms}</strong><small>等待 {m.waiting_rooms} 位</small></div>
      </div>
      <div className="health-section">
        <h3>主播供数</h3>
        <small className="muted">最后有效时间（北京时间） · {time(report.at)} 更新</small>
        {(rooms.length>0 || search) && <input type="search" aria-label="按主播昵称筛选供数" placeholder="搜索主播昵称" value={search} onChange={event=>setSearch(event.target.value)}/>}
      </div>
      <div className="health-table-scroll" tabIndex={0} aria-label="主播供数明细"><table className="health-table health-rooms"><thead><tr><th>主播</th><th>监控与连接</th>{freshColumns.map(([key,label])=><th key={key}>{label}</th>)}<th>礼物状态</th></tr></thead>
        <tbody>{visible.map(room=><tr key={room.id}>
          <th scope="row" title={room.nickname}>{room.nickname}</th>
          <td data-label="监控与连接"><b className={`health-state ${room.state}`}>{states[room.state]}</b><small>{room.connection==='account'?'账号消息':room.connection==='guest'?'游客消息':'无消息连接'} · 包 {time(room.at.packet)}</small>
            {room.status_checked_at&&<small>{providers[room.status_source]||'状态确认'} · {time(room.status_checked_at)}</small>}
            {room.status_error&&<small>{providers[room.status_provider]||'状态检查'} · {rankFailures[room.status_error]||room.status_error}</small>}
            {room.retry_at>report.at&&<small>重试 {time(room.retry_at)}</small>}</td>
          {freshColumns.map(([key,label])=><MetricCell key={key} room={room} name={key} label={label}/>)}
          <td data-label="礼物状态">{room.gift_status_text}{room.gift_error&&<small className="health-warning">{rankFailures[room.gift_error]||room.gift_error}</small>}{(room.gift_errors.parse>0||room.gift_errors.storage>0)&&<small>解析异常 {room.gift_errors.parse} · 入库异常 {room.gift_errors.storage}</small>}</td>
        </tr>)}{!visible.length&&<tr><td colSpan={8} className="muted">{rooms.length?'没有匹配的主播':'尚无监控主播'}</td></tr>}</tbody></table></div>
      <p className="health-note muted">礼物时间取自有效新增入库。暂未收到礼物时，连接状态和入库异常单独展示。</p>
      <div className="health-bottom" tabIndex={-1} aria-label="请求、资源和存储">
        <section><h3>HTTP 与退避</h3><p>开播检测 HTTP {number(sum(Object.values(http.status)))} 次 · 检查失败 {number(http.status_failures)}/{number(http.status_finished)}</p>
          <ScheduleStatus mode={http.rank_mode} tasks={report.tasks}/>
          <p>普通 HTTP 来源 · {providers[httpProviders?.source]||'待确认'}{http.rank_mode?.provider_state==='account_unavailable'?' · 等待有效登录':''}</p>
          <p>榜单调度 HTTP {number(sum(Object.values(http.ranks).map(r=>r.requests)))} 次 · HTTP 异常 {number(sum(Object.values(http.ranks).map(r=>r.errors)))}</p>
          {httpProviders&&<details open><summary>监控请求量与资料来源</summary>
            {Object.entries(httpProviders.counts).map(([mode, counts])=><small key={mode}>{providers[mode]} {number(sum(Object.values(counts).map(row=>row.requests)))} 次 · 网络或 HTTP 异常 {number(sum(Object.values(counts).map(row=>row.errors)))}</small>)}
            {Object.entries(httpProviders.jobs).flatMap(([mode, roles])=>Object.entries(roles).filter(([role])=>jobs[role]).map(([role, item])=>
              <small key={`${mode}:${role}`}>{providers[mode]} · {jobs[role]} · 上次成功 {time(item.last_success_at)}{item.error?` · ${rankFailures[item.restriction||item.error]||item.error}`:''}{item.retry_at>report.at?` · 重试 ${time(item.retry_at)}`:''}</small>))}
            {Object.entries(httpProviders.account_limits).map(([endpoint, limit])=><small key={endpoint}>{providers.account} · {endpoints[endpoint]||endpoint} · {rankFailures[limit.reason]||limit.reason} · {limit.probe?'正在检查恢复':`退避 ${Math.ceil(limit.retry_seconds)} 秒`}</small>)}
            <details><summary>端点请求次数</summary>{Object.entries(httpProviders.counts).flatMap(([mode, counts])=>Object.entries(counts).map(([endpoint, item])=>
              <small key={`${mode}:${endpoint}`}>{providers[mode]} · {endpoints[endpoint]||endpoint} · {number(item.requests)} 次</small>))}</details>
          </details>}
          {Object.entries(http.rank_sources).map(([key,source])=><small key={key}>{sources[key]||key} · 上次成功 {time(source.last_success_at)}{source.error?` · ${rankFailures[source.error]||source.error} · 待重试 ${time(source.retry_at)}`:source.interval_seconds?` · 当前间隔 ${source.interval_seconds} 秒`:''}</small>)}
          {limits.map(([endpoint,limit])=><small key={endpoint}>{endpoint} · {limit.probe_inflight?'正在检查恢复':`退避 ${limit.retry_seconds} 秒`}</small>)}
        </section>
        <section><h3>所属后台资源</h3><p>CPU {resources.cpu_percent==null?'—':`${resources.cpu_percent}%`} · 工作集 {mib(resources.working_bytes)}</p>
          <p>进程 {resources.process_count??'—'} · 线程 {resources.thread_count??'—'} · Node {resources.counts.node??'—'} · Chrome {resources.counts.chrome??'—'}</p>
          <p>SQLite {resources.database_readable?'可读':'待确认'} · 主库 {mib(resources.database_files['monitor.db'])} · WAL {mib(resources.database_files['monitor.db-wal'])}</p>
          <p className={resources.storage.low_disk?'health-state limited':''}>磁盘可用 {mib(resources.storage.disk_free_bytes)}{resources.storage.low_disk?' · 空间不足':''}</p>
          <small>采样 {time(resources.at)}</small>
          <details><summary>资源明细</summary>
            <small>仅 Python · CPU {resources.python_cpu_percent??'—'}% · 工作集 {mib(resources.python_memory?.working_bytes)} · 专用 {mib(resources.python_memory?.private_bytes)}</small>
            <small>SQLite 可重用 {mib(resources.storage.reusable_database_bytes)} · 备份 {resources.storage.scan_complete===false?'至少 ':''}{mib(resources.storage.manual_backup_bytes)}</small>
            <small>登录浏览器资料 {resources.storage.scan_complete===false?'至少 ':''}{mib(resources.storage.browser_profile_bytes)} · 所属进程不含外部网页浏览器</small>
          </details>
          <details><summary>历史保留与聚合</summary>
            <small>10 秒趋势 7 天 · 分钟 {resources.storage.minute_retention_days??90} 天 · 5 分钟、小时、场次和每日汇总长期保留</small>
            {Object.entries(resources.storage.history||{}).map(([key,value])=><small key={key}>{historyKinds[key]} · {value.at_least?'至少 ':''}{number(value.count)} 条</small>)}
            <small>最近聚合 {time(resources.storage.last_rollup_at)} · 最近清理 {time(resources.storage.last_prune_at)}</small>
          </details>
        </section>
      </div>
    </>}
    </div>
    <div className="modal-actions">
      <button className="text-button health-jump" onClick={e=>{
        const pane=e.currentTarget.closest('.health-modal').querySelector('.health-bottom');
        pane.focus({preventScroll:true});
        pane.scrollIntoView({block:'start'});
      }}>请求、资源和存储 ↓</button>
      <button className="secondary" onClick={onGuest}>游客验证</button><button className="secondary" onClick={onDiagnostics}>采集诊断</button></div>
  </Modal>;
}
