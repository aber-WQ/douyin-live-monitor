import React,{useEffect,useState,useRef} from 'react';
import './reporting.css';
import {downloadCsv,endDateInclusive} from './workflow.mjs';
import {GiftValue,useValuation} from './Valuation.jsx';
import {estimateDiamonds,centsDecimal,pricedDiamonds} from './valuation.mjs';
import {GiftHistory} from './GiftAnalytics.jsx';
import {liveStateLabel} from './live-status.mjs';
const num=v=>v==null?'—':Number(v).toLocaleString('zh-CN');
const bj=at=>at?new Date(at*1000).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false}):'进行中';
const today=()=>new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Shanghai'}).format(new Date());
const kinds={connecting:'连接准备',state_unknown:'直播状态待确认',connection_error:'连接异常',login_required:'需重新登录',waiting_capacity:'等待名额',paused:'用户暂停',restarting:'恢复连接',program_stopped:'程序未运行',abnormal_exit:'程序异常退出'};
export function LiveState({row}){
 const stream=liveStateLabel(row);
 const capture=row.status==='live'?'消息连接已建立':row.status==='waiting_capacity'?'等待采集名额':row.status==='checking'?stream:row.status_text||'等待确认';
 const hint=row.status==='waiting_capacity'?'等待采集名额；可暂停其他主播释放，等待期间不采集礼物':capture;
 return <small className={'room-status '+row.status} title={hint}><span className="status-dot"/>{stream}{row.status!=='offline'&&row.status!=='live'&&capture!==stream?' · '+capture:''}</small>;
}
export function TodayGiftValue({row,onOpen,summary=false}){
 const t=row.today_gifts||{};
 return <button className="today-gift-value" onClick={()=>onOpen(row.id)} title="北京时间当天跨场次已监测礼物，按当前礼物统计范围汇总">
   <GiftValue value={t.known_diamonds??0} quantity={t.quantity} unpriced={t.unpriced_quantity||0} estimates={summary?'face':'income'} scope={row.gift_scope} needsReview={t.counts_need_review} dense prominent={!summary}/>
 </button>;
}
export function InterruptionDialog({Modal,onClose,streamerId}){
 const [data,setData]=useState(null),[error,setError]=useState('');
 const [page,setPage]=useState(1);const cutoff=useRef(null);
 useEffect(()=>{
  let gone=false,pending=false;const ctrl=new AbortController();
  async function load(){if(document.hidden||pending)return;pending=true;try{const query=new URLSearchParams({page:String(page)});if(streamerId)query.set('streamer_id',streamerId);if(page>1&&cutoff.current)query.set('as_of',cutoff.current);const r=await fetch('/api/interruptions?'+query,{signal:ctrl.signal});if(!r.ok)throw Error('中断记录读取失败');const d=await r.json();if(!gone){cutoff.current=d.as_of;setData(d);setError('');}}catch(e){if(!gone&&e.name!=='AbortError')setError(e.message);}finally{pending=false;}}
  setData(null);setError('');load();const timer=setInterval(load,10000);document.addEventListener('visibilitychange',load);
  return()=>{gone=true;ctrl.abort();clearInterval(timer);document.removeEventListener('visibilitychange',load);};
 },[streamerId,page]);
 return <Modal title="采集中断记录 · 7 天" onClose={onClose} className="report-dialog">
  <p className="form-hint">记录本程序的连接中断、暂停、等待名额及未运行时段。不能据此判断期间主播一定在播或实际漏了多少礼物。持续时间截至最近记录时间。</p>
  {error&&<p role="alert">{error}</p>}
  {!data&&!error&&<p className="form-hint" role="status">正在读取中断记录…</p>}
  <div className="report-list"><table className="report-table interruption-table" aria-label="采集中断记录"><thead><tr><th>主播</th><th>原因</th><th>开始时间</th><th>结束时间</th><th>持续</th></tr></thead><tbody>
  {data?.items.map(e=><tr key={e.id}><td>{e.nickname||'已移出的主播'}</td><td data-label="原因">{kinds[e.kind]||e.kind}</td><td data-label="开始时间">{bj(e.start_at)}</td><td data-label="结束时间">{bj(e.end_at)}</td><td data-label="持续">{num(Math.round(e.duration))} 秒</td></tr>)}
  </tbody></table></div>
  {data&&!data.items.length&&<p className="form-hint">当前范围暂无记录</p>}
  {data&&<div className="modal-actions"><span>共 {num(data.total)} 条 · {page} / {data.pages} 页</span><button className="secondary" disabled={page<=1} onClick={()=>setPage(p=>p-1)}>上一页</button><button className="secondary" disabled={page>=data.pages} onClick={()=>setPage(p=>p+1)}>下一页</button></div>}
 </Modal>;
}
const reportHeaders=['主播','礼物数量','已知价值（钻）','未定价数量','在线峰值 / 平均','本期中断记录'];
function ReportEntry({row:r,onHistory}){
 const [open,setOpen]=useState(false);
 return <>
  <tr className="report-entry">
   <td>
    <strong>{r.nickname}</strong>{!!r.removed&&<small>（已移出）</small>}
    {r.history_ids?.length>1&&<small className="group-label">含重新添加前历史</small>}
    <div className="report-links">
     <button className="text-button" onClick={()=>onHistory(r)} aria-label={'查看'+r.nickname+'的历史送礼明细'}>历史明细</button>
     <button className="text-button" aria-expanded={open} onClick={()=>setOpen(!open)} aria-label={'查看'+r.nickname+'的礼物分类与每日汇总'}>
      分类与每日汇总 <i className={'bi bi-chevron-'+(open?'up':'down')} aria-hidden="true"/>
     </button>
    </div>
   </td>
   <td data-label={reportHeaders[1]} className="number">{num(r.quantity)}</td>
   <td data-label={reportHeaders[2]} className="number">
    <GiftValue value={r.known_diamonds} quantity={r.quantity} unpriced={r.unpriced_quantity} estimates="income" needsReview={r.counts_need_review} scope={r.gift_scope}/>
   </td>
   <td data-label={reportHeaders[3]} className="number">{num(r.unpriced_quantity)}</td>
   <td data-label={reportHeaders[4]}>{num(r.peak_online)} / {num(r.average_online==null?null:Math.round(r.average_online))}
    <small className="group-label">有效采样 {num(Math.round(r.online_seconds/60))} 分钟</small>
   </td>
   <td data-label={reportHeaders[5]}>{num(r.interruption_count)} 次 / {num(Math.round(r.interruption_seconds/60))} 分钟</td>
  </tr>
  {open&&<tr className="report-detail-row"><td colSpan={reportHeaders.length}>
   <p>首次收礼日期（全部留存汇总） {r.first_data_day||'暂无'}。在线均值仅统计同场相邻有效采样，间隔超过 30 秒不外推。</p>
   <div className="report-breakdowns">
    <div><h3>礼物分类</h3>{r.gifts.length?r.gifts.map(g=><p key={g.gift_id+g.gift_name}><span>{g.gift_name}</span><span>{num(g.quantity)} 个</span>
      <GiftValue value={g.known_diamonds} quantity={g.quantity} unpriced={g.unpriced_quantity} needsReview={r.counts_need_review}/></p>):<p>本期暂无已监测礼物</p>}</div>
    <div><h3>每日汇总</h3>{r.days.map(d=><p key={d.day}><span>{d.day}</span><span>{num(d.quantity)} 个</span>
      <GiftValue value={d.known_diamonds} quantity={d.quantity} unpriced={d.unpriced_quantity} needsReview={r.counts_need_review}/></p>)}</div>
   </div>
  </td></tr>}
 </>;
}
export function ReportPanel({rows,selectedId,onSelect,api,Modal}){
 const valuation=useValuation();
 const [period,setPeriod]=useState('day'),[value,setValue]=useState(today),[report,setReport]=useState(null),[error,setError]=useState('');
 const [clearOpen,setClearOpen]=useState(false),[before,setBefore]=useState(''),[clearing,setClearing]=useState(false),[refresh,setRefresh]=useState(0);
 const [sort,setSort]=useState('known_diamonds'),[ascending,setAscending]=useState(false),[compare,setCompare]=useState(false);
 const [showRemoved,setShowRemoved]=useState(false),[history,setHistory]=useState(null);
 useEffect(()=>{
  let gone=false,pending=false;const ctrl=new AbortController();
  async function load(){if(pending||document.hidden)return;pending=true;try{
   const r=await fetch('/api/reports?period='+period+'&value='+encodeURIComponent(value)+'&compare='+compare,{signal:ctrl.signal});const d=await r.json();
   if(!r.ok)throw Error(d.detail||'报表读取失败');if(!gone){setReport(d);setError('');}
  }catch(e){if(!gone&&e.name!=='AbortError')setError(e.message);}finally{pending=false;}}
  setReport(null);setError('');load();const timer=setInterval(load,10000);document.addEventListener('visibilitychange',load);
  return()=>{gone=true;ctrl.abort();clearInterval(timer);document.removeEventListener('visibilitychange',load);};
 },[period,value,refresh,compare]);
 const choices=(report?.rows||rows).filter(r=>showRemoved||!r.removed);
 const selected=selectedId?choices.find(r=>r.id===selectedId||r.history_ids?.includes(selectedId)):null;
 const effectiveId=selected?.id||null;
 useEffect(()=>{if(report&&selectedId&&selectedId!==effectiveId)onSelect(effectiveId);},[report,selectedId,effectiveId,onSelect]);
 const visible=(report?.rows||[]).filter(r=>(showRemoved||!r.removed)&&(!effectiveId||r.id===effectiveId)).sort((a,b)=>{
  const direction=ascending?1:-1;
  if(sort==='nickname')return a.nickname.localeCompare(b.nickname,'zh-CN')*direction;
  if(a[sort]==null)return b[sort]==null?0:1;
  if(b[sort]==null)return -1;
  return (a[sort]-b[sort])*direction;
 });
 const total=visible.reduce((s,r)=>({quantity:s.quantity+r.quantity,value:s.value+r.known_diamonds,unpriced:s.unpriced+r.unpriced_quantity}),{quantity:0,value:0,unpriced:0});
 const visibleIds=new Set(visible.map(r=>r.id));
 const previous=(report?.previous?.rows||[]).filter(r=>visibleIds.has(r.id)).reduce((s,r)=>s+r.known_diamonds,0);
 const comparisonNeedsReview=visible.some(r=>r.counts_need_review)||(report?.previous?.rows||[]).some(r=>visibleIds.has(r.id)&&r.counts_need_review);
 function exportRows(){
  const headers=['主播','分组','起始日期','结束日期','时区','统计范围','礼物数量','已知价值（钻）','未定价数量','在线峰值','有效采样平均在线','有效采样秒数','中断次数','中断秒数','口径说明','礼物面值估算（元）','平台扣除（%）','税前预计到账（元）','有效税率（%）','税后预计到账（元）','每元钻石数','估算说明'];
  const records=visible.map(r=>{
   const amounts=estimateDiamonds(r.counts_need_review?null:pricedDiamonds(r.known_diamonds,r.quantity,r.unpriced_quantity),valuation);
   return [r.nickname,r.group_name||'',report.from,endDateInclusive(report.to),'Asia/Shanghai',r.gift_scope==='room'?'全直播间':'房间主账号',r.quantity,r.known_diamonds,r.unpriced_quantity,r.peak_online,r.average_online==null?null:Math.round(r.average_online),Math.round(r.online_seconds),r.interruption_count,Math.round(r.interruption_seconds),r.counts_need_review?'数量待核；原记录值，非核实收入':'仅实际采集；非完整平台账单；价值不等于到账收益',centsDecimal(amounts.face),valuation.platform_fee_percent,centsDecimal(amounts.beforeTax),valuation.effective_tax_percent,centsDecimal(amounts.afterTax),valuation.diamonds_per_yuan,'按设定比例估算；税率留空则税后未估算；暂不计公会抽成；非实际结算'];
  });
  downloadCsv(`礼物报表-${period}-${value}.csv`,headers,records);
 }
 async function clear(e){e.preventDefault();if(!window.confirm('确定清理 '+before+' 之前的长期汇总？此操作无法恢复；七天明细和主播配置保留。'))return;
  setClearing(true);try{await api('/api/reports/clear','POST',{before});setClearOpen(false);setRefresh(x=>x+1);}catch(e){setError(e.message);}finally{setClearing(false);}}
 return <section className="panel report-panel" aria-label="礼物统计报表">
  <div className="report-heading">
   <h2>礼物统计报表</h2>
   <div className="report-actions">
    <button className="secondary" onClick={()=>setRefresh(x=>x+1)}><i className="bi bi-arrow-clockwise" aria-hidden="true"/> 刷新</button>
    <button className="primary" disabled={!report} onClick={exportRows}><i className="bi bi-download" aria-hidden="true"/> 导出 CSV</button>
   </div>
  </div>
  <div className="report-controls">
   <div className="report-scope">
    <div className="segmented" role="group" aria-label="报表周期">
     {[['day','按日'],['week','按周'],['month','按月']].map(([key,label])=>
      <button key={key} aria-pressed={period===key} className={period===key?'active':''}
        onClick={()=>{setPeriod(key);setValue(key==='month'?today().slice(0,7):today());}}>{label}</button>)}
    </div>
    <input aria-label="报表日期" type={period==='month'?'month':'date'} value={value} onChange={e=>{if(e.target.value)setValue(e.target.value);}}/>
    <select aria-label="报表主播" title={selected?.nickname} value={effectiveId||''} onChange={e=>onSelect(e.target.value||null)}>
     <option value="">{showRemoved?'全部主播（含已移出）':'当前监控主播'}</option>
     {choices.map(r=><option key={r.id} value={r.id}>{r.nickname}{r.removed?'（已移出）':''}</option>)}
    </select>
   </div>
   <div className="report-toggles">
    <label><input type="checkbox" checked={showRemoved} onChange={e=>setShowRemoved(e.target.checked)}/>显示已移出主播</label>
    <label><input type="checkbox" checked={compare} onChange={e=>setCompare(e.target.checked)}/>对比上期</label>
   </div>
  </div>
  {error&&<p className="form-error" role="alert">{error}</p>}
  {!report&&!error&&<p className="report-hint" role="status">正在读取报表…</p>}
  {report&&<>
   <p className="report-hint">北京时间 {report.from} — {endDateInclusive(report.to)} · {showRemoved?'包含已移出主播':'仅当前监控主播'} · 同一主播重新添加前的记录已计入</p>
   {visible.some(r=>r.counts_need_review)&&<p className="form-error" role="status">本期含旧记录或无法可靠计数的消息，数量与金额待核，暂停人民币和到账估算。已隔离的异常消息不计入已确认数量，缺少原始分组的历史不能自动重算。</p>}
   <div className="report-total-cards">
    <div className="report-value">已知礼物价值
     <GiftValue value={total.value} quantity={total.quantity} unpriced={total.unpriced} needsReview={visible.some(r=>r.counts_need_review)} estimates="income" scope={visible.length===1?visible[0].gift_scope:'aggregate'} prominent/>
     {compare&&report.previous&&(comparisonNeedsReview?<small>本期或上期含待核数据，不计算金额差值</small>:<small>较上期已知值 {total.value-previous>=0?'+':''}{num(total.value-previous)} 钻 · 上期 {num(previous)} 钻</small>)}
    </div>
    <div>礼物数量<strong>{num(total.quantity)} 个</strong></div>
    <div>未定价礼物<strong>{num(total.unpriced)} 个</strong><small>未计入已知价值</small></div>
    <div>报表主播<strong>{num(visible.length)} 位</strong></div>
   </div>
   {compare&&report.previous&&<p className="report-hint">上期 {report.previous.from} — {endDateInclusive(report.previous.to)}，按完整自然周期对比。当前周期可能尚未结束，两期都仅包含已采集数据。</p>}
  </>}
  <div className="report-heading report-rows-heading">
   <h3>主播明细</h3>
   <div className="report-sort">
    <select aria-label="报表排序指标" value={sort} onChange={e=>setSort(e.target.value)}>
     <option value="known_diamonds">礼物价值</option><option value="quantity">礼物数量</option>
     <option value="peak_online">在线峰值</option><option value="nickname">主播名字</option>
    </select>
    <button className="text-button" onClick={()=>setAscending(v=>!v)}>{ascending?'升序 ↑':'降序 ↓'}</button>
   </div>
  </div>
  <div className="report-list"><table className="report-table" aria-label="各主播礼物统计">
   <thead><tr>{reportHeaders.map(label=><th key={label} scope="col">{label}</th>)}</tr></thead>
   <tbody>
    {visible.map(r=><ReportEntry row={r} key={r.id} onHistory={setHistory}/>)}
    {report&&!visible.length&&<tr><td colSpan="6">当前筛选范围暂无主播。{!showRemoved&&'可勾选“显示已移出主播”查看历史。'}</td></tr>}
   </tbody>
  </table></div>
  <details className="statistics-notes">
   <summary>统计口径与数据范围</summary>
   <p>周报按周一至周日，月报按自然月。统计范围跟随每位主播的房间主账号或全直播间设置。钻石价值不等于到账收益，未知价格单列，小时助力人数不会简单累加。</p>
   <p>相同抖音主播 ID 的历史监控编号统一查询，不按昵称合并。原始礼物、价格与时间保留。移出仅停止监控，移出期间未采集的数据不能补回。顶部汇总、上期对比与 CSV 跟随当前筛选。</p>
   <p>中断次数按开始日、时长按跨日拆分。未记录中断不等于完整账单。旧数据只能回填实际还留存的记录，升级前跨日连击的增量时间和已删除的在线采样无法追溯。</p>
  </details>
  <div className="report-storage"><span>明细保留 7 天，日汇总长期保存</span><button className="text-button" onClick={()=>setClearOpen(true)}>清理旧汇总</button></div>
  {history&&<GiftHistory streamer={history} Modal={Modal} onClose={()=>setHistory(null)}/>}
  {clearOpen&&<Modal title="清理长期汇总" onClose={()=>!clearing&&setClearOpen(false)}><form onSubmit={clear}><p className="form-hint">仅允许清理七天明细保留期之前的日汇总和中断汇总。清理后无法再查询对应周月数据。</p><input required type="date" aria-label="清理此日期之前的汇总" value={before} onChange={e=>setBefore(e.target.value)}/>{error&&<p className="form-error" role="alert">{error}</p>}<div className="modal-actions"><button type="button" className="secondary" disabled={clearing} onClick={()=>setClearOpen(false)}>取消</button><button className="primary" disabled={!before||clearing}>确认清理</button></div></form></Modal>}
 </section>;
}
