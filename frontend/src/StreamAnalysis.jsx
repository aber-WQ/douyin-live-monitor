import React,{useEffect,useMemo,useState} from 'react';
import {dateTime,clock,number} from './formatting.mjs';
import {onlineReading} from './monitoring.mjs';
import {AnalysisChart} from './AnalysisChart.jsx';
import {ANALYSIS_TABS,INTERACTIONS,GIFT_METRICS,PHASES,observationTime,decimal,duration,localField,parseLocal,percent,signed,spanText} from './analysis-view.mjs';
import './stream-analysis.css';

const empty=[];
const defaults={flow:'online_net',activity:'chat_count',gifts:'gift_quantity',pk:'popularity'};
const pkMetrics={popularity:'本小时人气值',supporters:'平台助力人数'};

async function get(path,signal){
  const response=await fetch(path,{signal,cache:'no-store'});
  const body=await response.json();
  if(!response.ok)throw new Error(typeof body.detail==='string'?body.detail:'分析数据暂时无法读取');
  return body;
}

function useAnalysisRead(path,revision=0){
  const [state,setState]=useState({});
  useEffect(()=>{
    if(!path)return;
    const abort=new AbortController();
    get(path,abort.signal).then(value=>{if(!abort.signal.aborted)setState({path,value,revision});})
      .catch(error=>{if(!abort.signal.aborted)setState({path,error:error.message,revision});});
    return ()=>abort.abort();
  },[path,revision]);
  return state.path===path?{...state,refreshing:state.revision!==revision}:{};
}

function Table({label,head,children}){
  // Keep each measurement identifiable when a wide table reflows to two columns.
  const wide=head.length>4;
  return <div className={'analysis-scroll'+(wide?' analysis-wide':'')}><table aria-label={label}>
    <thead><tr>{head.map(title=><th key={title} scope="col">{title}</th>)}</tr></thead>
    <tbody>{wide?React.Children.map(children,row=>{
      if(!row)return null;
      return React.cloneElement(row,{},React.Children.map(row.props.children,(cell,index)=>
        cell?.props&&!cell.props.colSpan?React.cloneElement(cell,{'data-label':head[index]}):cell));
    }):children}</tbody>
  </table></div>;
}

function FlowResults({data}){
  const {summary,levels,movements}=data;
  const [movementPage,setMovementPage]=useState(0);
  const changes=summary.changes;
  const covered=levels.reduce((sum,row)=>sum+row.seconds,0);
  return <div className="analysis-flow-grid">
    <section><h3>在线变化</h3>
      <Table label="在线时间窗口变化" head={['窗口','净变化','增长率','实际跨度']}>
        {[1,5,15].map(minutes=>{
          const row=changes[minutes];
          return <tr key={minutes}><td>{minutes} 分钟</td><td>{signed(row?.delta)}</td>
            <td>{percent(row?.percent)}</td><td title={dateTime(row?.at)}>{duration(row?.seconds)}</td></tr>;
        })}
      </Table>
      <p className="muted">按实际观测端点对比。归档粒度不足或区间中断时显示 —，跨出所选范围的聚合量不计入。</p>
      <h3>在线人数分布 <small>连续十秒样本覆盖 {covered?duration(covered):'—'}</small></h3>
      <Table label="在线区间持续时长" head={['人数区间','可归类时长']}>
        {levels.map(row=><tr key={row.from}><td>{number(row.from)}{row.to==null?'+':`–${number(row.to-1)}`} 人</td>
          <td>{covered?<span className="analysis-level">{row.seconds>0&&<span style={{width:(row.seconds/covered*100)+'%'}}/>}{duration(row.seconds)}</span>:'—'}</td></tr>)}
      </Table>
    </section>
    <section><h3>在线快速涨跌 <small>{movements.length} 段</small></h3>
      <Table label="在线快速涨跌区间" head={['时间','持续','在线端点','净变化']}>
        {movements.slice(movementPage*20,(movementPage+1)*20).map(row=><tr key={row.start}><td title={spanText(row.start,row.end)}>{clock(row.start)}–{clock(row.end)}</td>
          <td>{duration(row.seconds)}</td><td>{number(row.before)} → {number(row.after)}</td>
          <td className={row.delta>0?'analysis-up':'analysis-down'}>{signed(row.delta)}</td></tr>)}
        {!movements.length&&<tr><td colSpan="4">此范围暂无可确认的快速涨跌区间</td></tr>}
      </Table>
      {movements.length>20&&<div className="analysis-pager"><button className="secondary" disabled={movementPage===0}
        onClick={()=>setMovementPage(p=>p-1)}>上一页</button><span>{movementPage+1} / {Math.ceil(movements.length/20)}</span>
        <button className="secondary" disabled={(movementPage+1)*20>=movements.length} onClick={()=>setMovementPage(p=>p+1)}>下一页</button></div>}
      <p className="muted">分布与涨跌区间使用连续十秒采样。断开时段不计入区间。</p>
    </section>
  </div>;
}

function ActivityTable({data,tab}){
  const metrics=tab==='gifts'?Object.fromEntries(Object.entries(GIFT_METRICS).slice(0,2)):INTERACTIONS;
  return <Table label={tab==='gifts'?'礼物采集统计':'观测互动统计'} head={['指标','已观测数量','每分钟平均','速率覆盖','一分钟峰值','峰值所在分钟']}>
    {Object.entries(metrics).map(([key,label])=>{
      const row=data.summary.activity[key];
      return <tr key={key}><th scope="row">{label}</th><td>{number(row?.count)}</td><td>{decimal(row?.rate)}</td>
        <td>{row?.seconds?duration(row.seconds):'—'}</td><td>{number(row?.peak?.count)}</td>
        <td>{row?.peak?spanText(row.peak.start,row.peak.end):'—'}</td></tr>;
    })}
  </Table>;
}

function Followers({data}){
  const fans=data.followers;
  return <section className="analysis-subsection"><h3>粉丝快照</h3>
    <Table label="粉丝快照及净变化" head={['场次附近最新快照','场内首次核实','结束后核实','本场快照净变化']}>
      <tr><td title={dateTime(fans.latest?.at)}>{number(fans.latest?.followers)}</td>
        <td title={dateTime(fans.first_at)}>{number(fans.first)}</td>
        <td title={dateTime(fans.end_at)}>{number(fans.end)}</td><td>{signed(fans.net)}</td></tr>
    </Table>
    <p className="muted">净变化使用此场可比较的粉丝快照。关注事件单独计数。</p>
  </section>;
}

function Tickets({data}){
  const t=data.tickets;
  const concentration=t.concentration;
  return <section className="analysis-subsection"><h3>人气票与礼物贡献</h3>
    {t.available?<><Table label="保留明细内的人气票" head={['已采集人气票','已识别去重送礼人','身份未识别票数','时段分配未知','跨界连击组']}>
      <tr><td>{number(t.tickets)}</td><td>{number(t.senders)}</td><td>{number(t.unidentified)}</td>
        <td>{number(t.unlocated)}</td><td>{number(t.crossing_groups)}</td></tr>
    </Table>
    <p className="muted">明细窗口 {spanText(t.from,t.through)}{t.partial?' · 部分覆盖':''}。送礼人曲线按区间内首次观测累计；跨界连击组保留在原账本。</p>
    <p className="muted">本地已识别送礼人与平台助力人数分别展示。每分钟礼物沿用采集时范围，明细按当前{data.streamer.gift_scope==='room'?'全厅':'主播'}范围查询。</p>
    {concentration?.basis!=null&&<Table label="已识别送礼人贡献集中度" head={['已识别送礼人已知钻石','第一位贡献占比','前五位','前十位','未识别身份已知钻石','未定价数量']}>
      <tr><td>{number(concentration.basis)}</td>{[1,5,10].map(k=><td key={k}>{percent(concentration.shares[k]*100)}</td>)}
        <td>{number(t.unknown_diamonds)}</td><td>{number(t.unpriced)}</td></tr></Table>}
    {t.review&&<p className="notice warning">该范围有待核礼物记录，贡献集中度暂缺。</p>}
    </>:<p className="muted">此范围已超过礼物明细保留期。分钟礼物汇总仍按归档展示。</p>}
  </section>;
}

const phaseMeasures=[
  ['纳入时长',row=>duration(row.duration),row=>`剔除其它 PK ${duration(row.excluded_seconds)} · ${row.partial_buckets} 个不完整桶`],
  ['在线覆盖',row=>row.online_seconds?duration(row.online_seconds):'—',row=>`消息 ${duration(row.monitor_seconds)} · 礼物连接 ${duration(row.gift_monitor_seconds)}`],
  ['平均 / 峰值在线',row=>`${decimal(row.online_average)} / ${number(row.peak)}`],
  ['在线净变化',row=>signed(row.online_delta)],
  ['人气净变化',row=>signed(row.ranks.popularity.delta),row=>`同小时端点跨度 ${duration(row.ranks.popularity.seconds)}`],
  ['助力净变化',row=>signed(row.ranks.supporters.delta),row=>`同小时端点跨度 ${duration(row.ranks.supporters.seconds)}`],
  ['弹幕 / 进场（每分钟）',row=>`${decimal(row.activity.chat_count.rate)} / ${decimal(row.activity.entry_count.rate)}`],
  ['点赞 / 关注（每分钟）',row=>`${decimal(row.activity.like_delta.rate)} / ${decimal(row.activity.follow_events.rate)}`],
  ['礼物 / 已知钻石',row=>`${number(row.activity.gift_quantity.count)} / ${number(row.activity.known_diamonds.count)}`],
];

function PKPhases({data}){
  const selected=data.selected_pk;
  if(!selected)return <p className="muted">选择一轮 PK 查看前、中、后阶段。</p>;
  if(!data.phases.length)return <p className="muted">此轮缺少可确认的起止时间，保留已观测时间点。</p>;
  const during=data.phases.find(row=>row.key==='during');
  const after=data.phases.find(row=>row.key==='after');
  const ratio=during?.online_average>0&&after?.online_average!=null?after.online_average/during.online_average*100:null;
  return <section className="analysis-subsection"><h3>PK 阶段对比</h3>
    <div className="analysis-scroll analysis-phases">
      <table aria-label="PK 前中后对齐统计">
        <thead><tr><th scope="col">阶段 / 北京时间</th>
          {data.phases.map(row=><th scope="col" key={row.key} data-phase={row.key} title={spanText(row.from,row.to)}>
            {PHASES[row.key]} <small>{row.from!=null?`${clock(row.from)}–${clock(row.to)}`:'—'}</small>
          </th>)}
        </tr></thead>
        <tbody>{phaseMeasures.map(([label,format,hint])=><tr key={label}>
          <th scope="row">{label}</th>
          {data.phases.map(row=><td key={row.key} data-phase={row.key} title={hint?.(row)}>{format(row)}</td>)}
        </tr>)}</tbody>
      </table>
    </div>
    <p className="muted">PK 后有覆盖的平均在线为 PK 中的 {percent(ratio)}。前后各取至多五分钟，剔除其它已观测 PK。分钟指标计入完整桶，分时差值只比较同小时内的相邻记录。</p>
    <p className="muted">{selected.coverage_gap?'此轮观测有缺口。':''}时间对齐用于比较，各指标变化不构成 PK 引起变化的证据。</p>
  </section>;
}

function IntervalTable({data,tab,metric}){
  const [page,setPage]=useState(0);
  const pageSize=20;
  const count=Math.ceil(data.intervals.length/pageSize);
  const key=tab==='activity'?metric:tab==='gifts'&&['known_diamonds','gift_quantity'].includes(metric)?metric:'online_net';
  const label=INTERACTIONS[key]||GIFT_METRICS[key]||'在线净变化';
  return <details className="analysis-subsection analysis-intervals"><summary>分时数据 · {data.intervals.length} 个观测桶</summary>
    <Table label="分时分析明细" head={['北京时间','粒度','在线末值','覆盖时长',label,'时段状态']}>
      {data.intervals.slice(page*pageSize,(page+1)*pageSize).map(row=><tr key={row.minute}>
        <td>{dateTime(row.minute)}</td><td>{row.interval_seconds/60} 分钟</td>
        <td title={dateTime(row.at)}>{number(row.online)}</td><td>{row.seconds?duration(row.seconds):'—'}</td>
        <td>{row.complete?signed(row[key]):'—'}</td><td>{row.complete?'完整桶':'范围边界'}</td>
      </tr>)}
      {!data.intervals.length&&<tr><td colSpan="6">此范围暂无分钟归档</td></tr>}
    </Table>
    {count>1&&<div className="analysis-pager"><button className="secondary" disabled={!page} onClick={()=>setPage(p=>p-1)}>上一页</button>
      <span>{page+1} / {count}</span><button className="secondary" disabled={page+1>=count} onClick={()=>setPage(p=>p+1)}>下一页</button></div>}
  </details>;
}

export function StreamAnalysis({rows,initial}){
  const anchors=useAnalysisRead('/api/analysis/anchors');
  const [id,setId]=useState(initial?.id||''),[room,setRoom]=useState(initial?.room||''),[battle,setBattle]=useState(initial?.battle||'');
  const [tab,setTab]=useState(initial?.battle?'pk':'flow'),[metrics,setMetrics]=useState(defaults);
  const [range,setRange]=useState(null),[draft,setDraft]=useState({from:'',to:''}),[inputError,setInputError]=useState('');
  const [revision,setRevision]=useState(0),[cursor,setCursor]=useState(null),[sessionCache,setSessions]=useState({});
  const options=anchors.value||empty;
  const pickId=id||options[0]?.id||'';
  const sessionPath=pickId?`/api/analysis/${encodeURIComponent(pickId)}/sessions`:'';
  const sessionQuery=cursor?`?${new URLSearchParams({before:cursor[0],before_room:cursor[1]})}`:'';
  const sessions=useAnalysisRead(sessionPath&&sessionPath+sessionQuery);
  useEffect(()=>{
    if(!sessions.value)return;
    setSessions(old=>{
      const items=cursor&&old.id===pickId?old.items:[];
      return {id:pickId,items:[...new Map([...items,...sessions.value.items].map(item=>[item.room_id,item])).values()]};
    });
  },[sessions.value,cursor,pickId]);
  const list=sessionCache.id===pickId?sessionCache.items:empty;
  const pickRoom=room||list[0]?.room_id||'';
  const params=new URLSearchParams({room_id:pickRoom});
  if(range){params.set('start',range.from);params.set('end',range.to);}
  if(battle)params.set('battle_id',battle);
  const response=useAnalysisRead(pickId&&pickRoom?`/api/analysis/${encodeURIComponent(pickId)}?${params}`:'',revision);
  const data=response.value;
  const live=rows.find(row=>!data?.confirmed_end&&row.stream_status==='live'&&
    String(row.anchor_id)===String(data?.streamer.anchor_id)&&String(row.room_id)===pickRoom);
  const reading=live?onlineReading(live):null;
  const metric=metrics[tab];
  const metricList=tab==='activity'?INTERACTIONS:tab==='gifts'?GIFT_METRICS:tab==='pk'?pkMetrics:null;
  const grain=useMemo(()=>[...new Set((data?.intervals||empty).map(row=>row.interval_seconds/60))].sort((a,b)=>a-b).join('／'),[data?.intervals]);
  function resetScope(){
    setBattle('');setRange(null);setDraft({from:'',to:''});setInputError('');
  }
  function apply(event){
    event.preventDefault();
    const from=parseLocal(draft.from||localField(data?.from)),to=parseLocal(draft.to||localField(data?.to));
    if(!(Number.isFinite(from)&&from>=0&&Number.isFinite(to)&&to>from)){setInputError('请选择有效的起止时间。');return;}
    setInputError('');setRange({from,to});
  }
  const observed=data?.summary&&observationTime(data.summary);
  return <section className="panel stream-analysis" aria-label="单场直播分析">
    <form className="analysis-controls" onSubmit={apply}>
      <div className="analysis-selection">
      <label>主播<select title={options.find(row=>row.id===pickId)?.nickname} value={pickId} onChange={event=>{setId(event.target.value);setRoom('');setCursor(null);resetScope();}}>
        {!options.length&&<option value="">{anchors.value?'暂无主播记录':'等待主播资料'}</option>}
        {pickId&&!options.some(row=>row.id===pickId)&&<option value={pickId}>指定主播</option>}
        {options.map(row=><option key={row.id} value={row.id}>{row.nickname}{row.removed?'（历史）':''}</option>)}
      </select></label>
      <label>场次<select value={pickRoom} onChange={event=>{setRoom(event.target.value);resetScope();}}>
        {!list.length&&!room&&<option value="">{pickId&&!sessions.value&&!sessions.error?'读取场次中…':'暂无场次'}</option>}
        {room&&!list.some(row=>row.room_id===room)&&<option value={room}>指定场次 {room}</option>}
        {list.map(scene=><option key={scene.room_id} value={scene.room_id}>{dateTime(scene.first_seen)} · {scene.detected_end_at?'已结束':'末次已观测'}</option>)}
      </select></label>
      {!!sessions.value?.next&&<button className="text-button" type="button" onClick={()=>setCursor(sessions.value.next)}>更早场次</button>}
      </div>
      <div className="analysis-range">
      <label>北京时间从<input type="datetime-local" step="1" value={draft.from||localField(data?.from)} onChange={event=>setDraft(old=>({...old,from:event.target.value}))}/></label>
      <label>到<input type="datetime-local" step="1" value={draft.to||localField(data?.to)} onChange={event=>setDraft(old=>({...old,to:event.target.value}))}/></label>
      </div>
      <div className="analysis-actions">
      <button className="primary" type="submit" disabled={!pickRoom}>应用范围</button>
      <button className="secondary" type="button" onClick={()=>{setRange(null);setDraft({from:'',to:''});setInputError('');}}>整场</button>
      <button className="text-button" type="button" disabled={!pickRoom||response.refreshing} onClick={()=>setRevision(v=>v+1)}>{response.refreshing?'刷新中…':'刷新分析'}</button>
      </div>
    </form>
    {(inputError||response.error||sessions.error||anchors.error)&&<p className="notice warning" role="alert">{inputError||response.error||sessions.error||anchors.error}</p>}
    {!data?<p className="analysis-empty muted">{pickRoom&&!response.error?'正在读取场次归档…':'选择已有观测记录的主播及场次。'}</p>:<>
      <div className="analysis-context">
        <span>{data.streamer.nickname} · 房间 {data.room_id}</span>
        <span>{spanText(data.from,data.to)} · 软件观测</span>
        {observed&&<span title="有效在线区间内，在线人数乘以观测分钟数的合计。未观测时段不计入，不能据此推算独立观众人数。">累计在线 {decimal(observed.personMinutes)} 人·分钟</span>}
        <span>在线覆盖 {observed?`${percent(observed.coverage)} · `:''}{data.summary.online_seconds?duration(data.summary.online_seconds):'—'} / {duration(data.summary.duration)} · {grain?grain+' 分钟归档':'暂无分钟归档'}</span>
      </div>
      <div className="analysis-summary" role="group" aria-label="选定时段摘要">
        <div><span>{reading?'实时在线':'所选区间末次在线'}</span><strong>{number(reading?reading.value:data.summary.online_latest?.[1])}</strong>
          <small>{reading?.state==='stale'?'停更 · ':''}{dateTime(reading?reading.at:data.summary.online_latest?.[0])}</small></div>
        <div><span>平均在线</span><strong>{decimal(data.summary.online_average)}</strong><small>{data.summary.online_basis==='samples'?'相邻十秒样本加权':'有效覆盖时长加权'}</small></div>
        <div><span>在线观测峰值</span><strong>{number(data.summary.peak)}</strong>
          <small>{data.summary.peak_at?dateTime(data.summary.peak_at):data.summary.peak_window?`桶内 · ${clock(data.summary.peak_window[0])}–${clock(data.summary.peak_window[1])}`:'—'}</small></div>
        <div><span>已观测进场速度</span><strong>{decimal(data.summary.activity.entry_count.rate)}</strong><small>次 / 分钟 · 按有效覆盖</small></div>
      </div>
      <div className="analysis-chart-controls">
        <div className="segmented" role="group" aria-label="分析分类">
          {Object.entries(ANALYSIS_TABS).map(([key,label])=><button key={key} type="button" className={tab===key?'active':''}
            onClick={()=>setTab(key)} aria-pressed={tab===key}>{label}</button>)}
        </div>
        {metricList&&<label>走势指标<select value={metric} onChange={event=>setMetrics(old=>({...old,[tab]:event.target.value}))}>
          {Object.entries(metricList).map(([key,label])=><option key={key} value={key}>{label}</option>)}
        </select></label>}
        {tab==='pk'&&<label>PK 回合<select value={battle} onChange={event=>setBattle(event.target.value)}>
          <option value="">选择观测回合</option>{data.pk.map(item=><option key={item.battle_id} value={item.battle_id}>
            {clock(item.start||item.observed_from)} · {item.opponents||item.battle_id} · {item.state==='finished'?'已结束':'观测未完整'}
          </option>)}
        </select></label>}
      </div>
      <AnalysisChart data={data} tab={tab} metric={metric}/>
      {data.summary.partial_buckets>0&&<p className="analysis-boundary muted">有 {data.summary.partial_buckets} 个归档桶与所选边界交叉，分时计数按可归属的完整桶汇总。</p>}
      {tab==='flow'&&<FlowResults key={`flow:${data.room_id}:${data.from}:${data.to}`} data={data}/>}
      {tab==='activity'&&<><ActivityTable data={data} tab={tab}/><Followers data={data}/></>}
      {tab==='gifts'&&<><ActivityTable data={data} tab={tab}/><Tickets data={data}/></>}
      {tab==='pk'&&<PKPhases data={data}/>}
      <IntervalTable key={`intervals:${data.room_id}:${data.from}:${data.to}`} data={data} tab={tab} metric={metric}/>
    </>}
  </section>;
}
