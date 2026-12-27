import {dateTime} from './formatting.mjs';
import {wealthEstimate} from './wealth-estimate.mjs';
import React,{useEffect,useMemo,useRef,useState} from 'react';
import {queryError,badgeLabel,badgeImageUrl,guardMedalImageUrl,planReferenceBatches,runFansBatches,entitlementState,starGuardPresentation,partitionFansResults} from './fans-query.mjs';

function WealthReference({level}){
  const estimate=wealthEstimate(level);
  const note=estimate
    ? `按公开参考表约 ${estimate.coins.toLocaleString('zh-CN')} 抖币，每 10 抖币折合 1 元。等级规则、活动和充值渠道会影响实际花费。无法据此判断个人账单或在某位主播处的消费。`
    : '没有可用的财富等级或对应的达级参考金额。';
  return <div className="fans-wealth" title={note} aria-description={note} tabIndex={0}>
    <span><i className="bi bi-gem" aria-hidden="true"/> 财富等级 <strong>{level==null?'未返回':`Lv.${level}`}</strong></span>
    {estimate&&<span className="fans-cost">达级参考 <strong>约 {estimate.yuan.toLocaleString('zh-CN')} 元</strong></span>}
  </div>;
}

function QueryAvatar({src,name,large=false}){
  const [failed,setFailed]=useState(false);
  useEffect(()=>setFailed(false),[src]);
  return <span className={`fans-avatar ${large?'large':''}`}>{src&&!failed?<img src={src} alt={`${name}头像`} referrerPolicy="no-referrer" onError={()=>setFailed(true)}/>:<i className="bi bi-person-fill" aria-hidden="true"/>}</span>;
}

function Entitlement({value,name,icon,image,badgeName,description:provided,detail,variant=''}){
  const [failed,setFailed]=useState(false);
  useEffect(()=>setFailed(false),[image]);
  const state=entitlementState(value),description=provided||(state==='on'?'已开通':state==='off'?'未开通':'接口未返回可核实状态');
  const hasImage=Boolean(image&&!failed);
  return <span className={`fans-inline-mark ${state} ${variant} ${name==='会员'?'member-medal':'guard-medal'} ${hasImage?'has-image':''}`} role="img" tabIndex={0} aria-label={`${name}：${description}${badgeName?'，'+badgeName:''}`} aria-description={detail} title={`${name}：${description}${badgeName?' · '+badgeName:''}${detail?'。'+detail:''}`}>
    {name==='会员'?<span className="member-medal-label" aria-hidden="true">V</span>:hasImage?<><span className="guard-medal-art"><img src={image} alt="" referrerPolicy="no-referrer" onError={()=>setFailed(true)}/></span>{badgeName&&<span className="guard-medal-name" aria-hidden="true">{badgeName}</span>}</>:<i className={`bi bi-${icon}${state==='unknown'?'':'-fill'}`} aria-hidden="true"/>}{state==='unknown'&&<small aria-hidden="true">—</small>}
  </span>;
}
function BadgeCard({row}){
  const guardian=starGuardPresentation(row),image=badgeImageUrl(row),[failed,setFailed]=useState(false);
  useEffect(()=>setFailed(false),[image]);
  const dim=row.platform_fan_status===2,found=row.state==='found'&&Number.isInteger(row.level)&&row.level>0;
  const member=row.membership===true?'已开通':row.membership===false?'未开通':'未确认';
  return <article className={`fans-badge-row ${found?'found':'unknown'} ${dim?'unlit':''}`} tabIndex={0}
    aria-label={`${row.anchor_name}，${badgeLabel(row)}，会员${member}，星守护${guardian.description}（按徽章推定）`}
    title={`${row.message}。会员：${member}。星守护：${guardian.description}（按徽章推定）。${guardian.detail}`}>
    <header className="fans-row-heading"><QueryAvatar src={row.anchor_avatar} name={row.anchor_name}/><strong title={row.anchor_name}>{row.anchor_name}</strong></header>
    <div className="fans-row-icons">
      <span className="fans-real-badge" title="灯牌">{image&&!failed?<img src={image} alt={`${row.anchor_name}灯牌徽章`} referrerPolicy="no-referrer" onError={()=>setFailed(true)}/>:<i className="bi bi-award" aria-label="灯牌图片未返回"/>}</span>
      <Entitlement value={row.membership} name="会员" icon="patch-check"/><Entitlement {...guardian} name="星守护" icon="star" image={guardMedalImageUrl(row)} badgeName={row.badge_name}/>
    </div>
    <div className="fans-row-level"><strong>{badgeLabel(row)}</strong>{dim&&<small>未点亮</small>}</div>
  </article>;
}

function FansQueryContent({appToken,library}){
  const [target,setTarget]=useState(''),[anchorText,setAnchorText]=useState(''),[selected,setSelected]=useState(null);
  const {items:anchors,loading}=library;
  const [saving,setSaving]=useState(false),[anchorError,setAnchorError]=useState('');
  const [busy,setBusy]=useState(false),[error,setError]=useState(''),[result,setResult]=useState(null);
  const [progress,setProgress]=useState(null);
  const [search,setSearch]=useState(''),[conditionsOpen,setConditionsOpen]=useState(true);
  const controller=useRef(null),active=useRef(true);
  const scroll=useRef(null),focusTarget=useRef(false);
  useEffect(()=>{
    if(conditionsOpen&&!busy&&focusTarget.current){
      focusTarget.current=false;
      scroll.current?.querySelector('#fans-target')?.focus();
    }
  },[conditionsOpen,busy]);
  useEffect(()=>{scroll.current?.scrollTo(0,0);},[conditionsOpen]);
  const referenceController=useRef(null);
  useEffect(()=>{
    active.current=true;
    return()=>{active.current=false;controller.current?.abort();referenceController.current?.abort();};
  },[]);
  const anchorById=useMemo(()=>new Map(anchors.map(row=>[row.anchor_id,row])),[anchors]);
  const chosen=useMemo(()=>selected===null?[...anchorById.keys()]:selected.filter(id=>anchorById.has(id)),[selected,anchorById]);
  const visible=anchors.filter(r=>(r.nickname+' '+r.anchor_id).toLowerCase().includes(search.toLowerCase()));
  async function changeReference(path,method,body){
    const ctrl=new AbortController();referenceController.current=ctrl;setSaving(true);setAnchorError('');
    try{
      const d=await library.change(path,method,body,ctrl.signal);
      if(!active.current)return;
      setSelected(ids=>ids===null?null:d.anchor?[...new Set([...ids,d.anchor.anchor_id])]:ids.filter(id=>d.items.some(a=>a.anchor_id===id)));
      if(d.anchor)setAnchorText('');
      setResult(null);setProgress(null);
    }catch(e){if(active.current&&e.name!=='AbortError')setAnchorError(e.message);}
    finally{if(active.current)setSaving(false);}
  }
  function toggle(id){
    setResult(null);setError('');
    if(chosen.includes(id)){setSelected(chosen.filter(x=>x!==id));return;}
    setSelected([...chosen,id]);
  }
  async function submit(event){
    event?.preventDefault();if(busy||saving||loading||!target.trim()||!chosen.length)return;setError('');setResult(null);setProgress(null);
    const ctrl=new AbortController();controller.current=ctrl;setBusy(true);
    try{
      await runFansBatches({target:target.trim(),batches:planReferenceBatches(chosen),signal:ctrl.signal,
        request:async(body,signal)=>{
          const r=await fetch('/api/fans/query',{method:'POST',signal,
            headers:{'Content-Type':'application/json','X-App-Token':appToken},body:JSON.stringify(body)});
          const d=await r.json();if(!r.ok)throw Error(queryError(d));return d;
        },
        cancelContext:async query_token=>{
          await fetch('/api/fans/query/cancel',{method:'POST',keepalive:true,headers:{'Content-Type':'application/json','X-App-Token':appToken},body:JSON.stringify({query_token})});
        },
        onProgress:p=>{if(active.current)setProgress(p);},
        onBatch:d=>{if(active.current){setConditionsOpen(false);setResult(previous=>{
          if(!previous)return d;
          const merged=new Map([...previous.results,...d.results].map(r=>[r.anchor_id,r]));
          return {...d,results:[...merged.values()],request_count:previous.request_count+d.request_count};
        });}}
      });
      if(active.current)setConditionsOpen(false);
    }catch(e){if(active.current){if(e.name==='AbortError')setProgress(p=>p?{...p,state:'cancelled'}:null);else {setError(e.message);setProgress(p=>p?{...p,state:'stopped'}:null);}}}
    finally{if(active.current)setBusy(false);}
  }
  const displayRows=[...(result?.results||[])];
  if(result&&!busy){
    const returned=new Set(displayRows.map(row=>row.anchor_id));
    chosen.forEach(id=>{if(!returned.has(id)){
      const anchor=anchorById.get(id);
      displayRows.push({anchor_id:id,anchor_name:anchor.nickname,anchor_avatar:anchor.avatar,state:'unknown',level:null,
        message:result.stopped?.anchor_id===id?result.stopped.message:'本次尚未取得该主播的资料，不代表没有灯牌'});
    }});
  }
  const {found,unknown}=partitionFansResults(displayRows);
  const progressText=({waiting:'等待下一批，控制请求频率',querying:'正在核查',completed:'已完成',cancelled:'已取消',stopped:'已停止'})[progress?.state]||'';
  function editConditions(){controller.current?.abort();focusTarget.current=true;setConditionsOpen(true);}
  return <section className="fans-query-panel" aria-label="灯牌查询内容">
    <div className="fans-query-scroll" ref={scroll}>
    {conditionsOpen&&!busy&&<form id="fans-query-form" onSubmit={submit}>
      <div className="fans-condition-grid"><section className="fans-target-input">
      <label htmlFor="fans-target">被查用户的抖音号或个人主页分享链接</label>
      <textarea id="fans-target" data-initial-focus value={target} maxLength={3000} rows={2} disabled={busy} required
        placeholder="粘贴个人主页分享内容，或填写准确抖音号" onChange={e=>{setTarget(e.target.value);setResult(null);setProgress(null);}}/>
      <p className="form-hint">无需登录被查账号。关闭弹窗后清除用户和结果。</p>
      </section><section className="fans-anchor-input">
      <label htmlFor="fans-anchor">添加查询主播</label>
      <div className="fans-add-reference"><input id="fans-anchor" value={anchorText} maxLength={3000} disabled={busy||saving||loading} placeholder="主播抖音号、主页或完整直播间链接"
        onChange={e=>setAnchorText(e.target.value)} onKeyDown={e=>{if(e.key==='Enter'){e.preventDefault();if(anchorText.trim()&&!saving)changeReference('/api/fans/anchors','POST',{url:anchorText.trim()});}}}/>
        <button type="button" className="secondary" disabled={busy||saving||loading||!anchorText.trim()} onClick={()=>changeReference('/api/fans/anchors','POST',{url:anchorText.trim()})}>{saving?'处理中…':'添加主播'}</button></div>
      <p className="form-hint">仅保存到本机的灯牌主播库，不会开启监控。</p>
      {(anchorError||library.error)&&<p className="form-error" role="alert">{anchorError||library.error}</p>}
      </section></div>
      <div className="fans-anchor-toolbar"><label htmlFor="fans-anchor-search">查询主播 <small>已选 {chosen.length} / {anchors.length}</small></label>
        <input type="search" id="fans-anchor-search" placeholder="搜索主播昵称或 ID" value={search} onChange={e=>setSearch(e.target.value)} onKeyDown={e=>{if(e.key==='Enter')e.preventDefault();}}/>
        <span><button className="text-button" type="button" disabled={busy||saving||!anchors.length} onClick={()=>{setSelected(null);setResult(null);setProgress(null);}}>全选</button><button className="text-button" type="button" disabled={busy||saving} onClick={()=>{setSelected([]);setResult(null);setProgress(null);}}>清空选择</button></span></div>
      <fieldset className="fans-anchor-options" disabled={busy||saving}><legend>选择参照主播</legend>
        {visible.map(r=><div className="fans-reference" key={r.anchor_id}><label><input type="checkbox" checked={chosen.includes(r.anchor_id)} onChange={()=>toggle(r.anchor_id)}/><QueryAvatar src={r.avatar} name={r.nickname}/><span title={r.nickname}>{r.nickname}</span></label><button className="text-button" type="button" aria-label={`移除查询主播${r.nickname}`} title="从查询列表移除" onClick={()=>changeReference('/api/fans/anchors/'+r.anchor_id,'DELETE')}>×</button></div>)}
        {!anchors.length&&<p className="form-hint">{loading?'正在读取主播…':'先添加要核查的主播'}</p>}{!!anchors.length&&!visible.length&&<p className="form-hint">没有匹配的主播</p>}
      </fieldset>
    </form>}
    {((result&&!conditionsOpen)||busy)&&<section className="fans-person-card" aria-label="被查用户">
      <QueryAvatar src={result?.person.avatar} name="被查用户" large/>
      <div className="fans-person-identity"><h3 title={result?.person.nickname}>{result?.person.nickname||'正在核对用户'}</h3><p>抖音号 {result?.person.display_id||'未返回'}</p></div>
      <span className={`fans-identity-status ${result?'verified':''}`}><i className={`bi bi-${result?'check-circle-fill':'hourglass-split'}`} aria-hidden="true"/>{result?'已核对身份':'核对中'}</span>
      {result&&<WealthReference level={result.person.wealth_level}/>}
      {progress&&<div className="fans-progress" role="status"><div><strong>{progressText} {progress.processed} / {progress.total}</strong></div><progress aria-label="灯牌查询进度" value={progress.processed} max={progress.total||1}/></div>}
    </section>}
    {error&&<p className="form-error" role="alert">{error}</p>}
    {result&&!conditionsOpen&&<div className="fans-query-result" role="status">
      {wealthEstimate(result.person.wealth_level)&&<p className="fans-estimate-note">达级金额按公开财富等级表估算，仅供参考，无法反映个人实际消费或在单个直播间的打赏。</p>}
      <div className="fans-section-title"><h3><i className="bi bi-list-ul" aria-hidden="true"/> 查询结果</h3><span>按灯牌等级从高到低 · 已确认 {found.length}</span></div>
      {!!found.length&&<div className="fans-badge-grid">{found.map(r=><BadgeCard key={r.anchor_id} row={r}/>)}</div>}
      {!!unknown.length&&<details className="fans-unknown-list"><summary>未确认 {unknown.length} 位主播的灯牌</summary><div className="fans-badge-grid">{unknown.map(r=><BadgeCard key={r.anchor_id} row={r}/>)}</div></details>}
      <p className="form-hint">查询于 {dateTime(result.checked_at)} · 本次 {result.request_count} 次HTTP请求</p>
    </div>}
    <details className="fans-query-notes"><summary>使用说明与结果含义</summary><p>主播库独立保存在本机，也可从监控列表或抖音榜单快捷添加；不自动开启监控或礼物连接。被查用户和结果只留本次弹窗，关闭即清除并取消未完成任务。</p><p>只核查所选主播，不枚举全站；无需登录。会员明确开通亮、未开通暗，未知带“—”。会员V是本软件文字标记；星守护使用平台徽章图示，带返回的粉丝团名字，图示等级按约定复用灯牌等级。星守护按徽章推定：亮牌未到期、灰牌已到期、普通灯牌未开通（含长期到期）；未取得精确有效期，不是付费订单查询。</p><p>无返回、未知样式或身份冲突仍为未确认，不能当未开通。悬停该行可查看详细状态。贡献、会员周期暂未支持。</p><p>总选择数不设额外上限，内部每批5位、开始间隔至少10秒；同次查询复用游客和已核实身份，请求仍串行节流。平台限制时立即停止，保留已确认结果。</p></details>
    </div>
    {/* Separate action groups so switching to the form cannot turn a click into a submit. */}
    {conditionsOpen&&!busy?<div key="conditions" className="fans-submit">
      {result?<button className="text-button" type="button" onClick={()=>setConditionsOpen(false)}>返回结果</button>:<span>将核查 {chosen.length} 位主播</span>}
      <button className="primary" form="fans-query-form" type="submit" disabled={saving||loading||!target.trim()||!chosen.length}>查询灯牌</button>
    </div>:<div key="results" className="fans-result-actions">
      {busy?<button type="button" className="secondary" onClick={()=>controller.current?.abort()}><i className="bi bi-stop-circle" aria-hidden="true"/> 取消查询</button>:<button type="button" className="secondary" disabled={!target.trim()||!chosen.length} onClick={()=>submit()}><i className="bi bi-arrow-clockwise" aria-hidden="true"/> 重新查询</button>}
      {!conditionsOpen&&<button type="button" className="primary" onClick={editConditions}><i className="bi bi-pencil-square" aria-hidden="true"/> 修改查询条件</button>}
    </div>}
  </section>;
}
export const FansQueryPanel=React.memo(FansQueryContent);
