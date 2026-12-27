import React, {memo,useMemo,useState} from 'react';
import {AudienceDetails} from './AudienceDetails.jsx';
import {TrendChart} from './Charts.jsx';
import {MetricValue,OnlineValue} from './MonitorValues.jsx';
import {useTrendHistory} from './MonitoringTools.jsx';
import {clock,dateTime,number} from './formatting.mjs';
import {detailTrendData,observationRate,onlineChange,rateText,recentLikeRate,signedMetric} from './session-insights.mjs';
import './streamer-insights.css';

const EMPTY=[];
const comparisonWindows=[1,5,15];
const trendRanges=[['30m','最近 30 分钟'],['1','最近 1 小时'],['6','最近 6 小时'],['24','最近 24 小时'],['168','最近 7 天'],['session','本场完整趋势']];
function duration(seconds){
  const n=Math.round(seconds);
  return n<60?n+'秒':(n>=3600?Math.floor(n/3600)+'小时':'')+Math.floor(n%3600/60)+'分'+(n>=3600?'':n%60+'秒');
}
const seconds=value=>value>0?`有效观测 ${number(Math.round(value))} 秒`:'等待有效观测区间';
const snapshot=value=>value?`快照 ${dateTime(value)}`:'等待有效快照';

function Fact({label,value,tip,status}) {
  return <div title={tip}><dt>{label}</dt><dd>{value}{status&&<small>{status}</small>}</dd></div>;
}

export const StreamerInsights=memo(function StreamerInsights({row,epoch}) {
  const [window,setWindow]=useState(5);
  const m=row.workbench_metrics||{};
  const live=row.enabled&&row.stream_status==='live';
  const change=onlineChange(row,window);
  const recent=recentLikeRate(row);
  const average=observationRate(m.like_delta,m.like_seconds);
  const pending=!live ? (!row.enabled?'监控已暂停':row.stream_status==='offline'?'未开播':'状态待确认')
    :row.session_likes==null?'等待累计点赞'
    :row.session_likes_stale?'点赞待更新'
    :row.like_window_seconds==null?'等待连续样本'
    :row.like_window_seconds>=60?'等待可比样本':`已观测 ${row.like_window_seconds} / 60 秒`;
  return <section className="streamer-insights" aria-label="本场监控数据">
    <div className="insight-overview">
      <section className="insight-online" aria-label="在线人数对比">
        <span className="insight-label">实时在线人数</span>
        <OnlineValue row={row} detail/>
        <div className="insight-compare">
          <div className="segmented" role="group" aria-label="在线人数比较区间">
            {comparisonWindows.map(minutes=><button key={minutes} type="button" aria-pressed={minutes===window}
              className={minutes===window?'active':''} onClick={()=>setWindow(minutes)}>{minutes} 分钟</button>)}
          </div>
          <div className="insight-change" title={change?`间隔 ${Math.round(change.seconds)} 秒 · 取样于 ${clock(row.online_compared_at)}`:'等待同场次连续在线样本'}>
            <span>较{window}分钟前</span>
            <strong className={change?.delta>0?'positive':change?.delta<0?'negative':''}>{signedMetric(change?.delta)}</strong>
            {change?.percent!=null&&<small>{signedMetric(change.percent,1)}%</small>}
          </div>
        </div>
      </section>
      <dl className="insight-facts">
        <Fact label={live?'本场在线峰值':'最后观测峰值'} value={number(row.monitored_online_peak)} tip={row.monitored_online_peak_at?`软件观测于 ${dateTime(row.monitored_online_peak_at)}`:undefined}/>
        <Fact label="本场平均在线" value={number(m.average_online==null?null:Math.round(m.average_online))} tip={seconds(m.online_seconds)}/>
        <Fact label={live?'本场累计点赞':'上次累计点赞'} value={number(row.session_likes)} tip={row.session_likes_at?`更新于 ${dateTime(row.session_likes_at)}`:undefined}
          status={row.session_likes!=null&&row.session_likes_stale?'待更新':null}/>
        <Fact label="当前粉丝总数" value={number(m.followers)} tip={snapshot(m.followers_at)} status={m.followers_at?`快照 ${clock(m.followers_at).slice(0,5)}`:null}/>
        <Fact label="近 1 分钟点赞速度" value={rateText(recent?.per_minute)}
          status={recent?`截至 ${clock(recent.at)}`:pending}
          tip={recent?`${seconds(recent.seconds)} · 按累计点赞差和实际间隔折算`:'需要同一连接连续观测至少 60 秒。没有原生消息时间时按接收时间计算。'}/>
        <Fact label="本场平均点赞速度" value={rateText(average)}
          status={average!=null?seconds(m.like_seconds):live&&row.session_likes!=null&&!row.session_likes_stale?'等待有效区间':pending}
          tip="仅统计本场连续有效的累计点赞差与覆盖时长，排除断线和缺失区间。"/>
        <Fact label="平均已观测进场速度" value={rateText(observationRate(m.entry_count,m.monitor_seconds))} tip={`${seconds(m.monitor_seconds)}${m.entry_count!=null?` · 已观测 ${number(m.entry_count)} 次`:''}`}/>
        <Fact label="粉丝日净变化" value={signedMetric(m.followers_net)} tip="相邻日期末次可比较的粉丝快照之差"/>
      </dl>
    </div>
    <section className="insight-activity" aria-label="已观测互动">
      <h3>已观测互动 <small title="每 10 秒合并本场已入库和待提交的观测数据，缺失不补零">本场累计</small></h3>
      <dl className="insight-facts">
        <Fact label="弹幕数量" value={number(m.chat_count)}/>
        <Fact label="弹幕速度" value={rateText(observationRate(m.chat_count,m.monitor_seconds))} tip={seconds(m.monitor_seconds)}/>
        <Fact label="关注事件" value={number(m.follow_events)}/>
        <Fact label="分享事件" value={number(m.share_events)}/>
        <Fact label="加入粉丝团" value={number(m.club_joins)}/>
        <Fact label="粉丝团升级" value={number(m.club_upgrades)}/>
      </dl>
    </section>
    <div className="insight-rank">
      <div><span>本小时人气值</span><MetricValue row={row} metric="popularity" epoch={epoch}/></div>
      <div><span>本小时助力人数</span><MetricValue row={row} metric="supporters" epoch={epoch}/></div>
      {m.monitor_seconds>0&&<span className="insight-coverage" title="同场累计有效观测时长，排除未观测的断线间隔。各指标按各自有效样本计算。">
        有效监测 <strong>{duration(m.monitor_seconds)}</strong>
        {m.online_seconds>0&&<> · 在线采样 <strong>{duration(m.online_seconds)}</strong></>}
      </span>}
    </div>
  </section>;
});

export const StreamerTrend=memo(function StreamerTrend({row,cache}) {
  const [range,setRange]=useState('1');
  const [metric,setMetric]=useState('online');
  const active=range==='session'&&!row.room_id?'30m':range;
  const history=useTrendHistory([row.id],active,0,true,cache,row.room_id,true);
  const data=history.data;
  const points=data.series[0]?.points||EMPTY;
  const plot=useMemo(()=>detailTrendData(points,metric,data.bucket_seconds),[points,metric,data.bucket_seconds]);
  const value=row.enabled&&row.stream_status==='live'&&!row[`${metric}_stale`]?row[metric]:null;
  const unit=metric==='popularity'?'':' 人';
  const tiers=plot.resolutions.map(([source,bucket])=>{
    const label=source===10?'10 秒采样':source===60?'分钟聚合':'5 分钟聚合';
    return bucket>source?`${label}（每 ${bucket} 秒取末值）`:label;
  });
  return <section className="insight-trend" aria-label="主播数据趋势">
    <div className="insight-trend-heading">
      <h3>数据趋势</h3>
      <div className="segmented" role="group" aria-label="详情趋势指标">
        <button className={metric==='online'?'active':''} aria-pressed={metric==='online'} onClick={()=>setMetric('online')}>在线人数</button>
        <button className={metric==='popularity'?'active':''} aria-pressed={metric==='popularity'} onClick={()=>setMetric('popularity')}>人气值</button>
        <button className={metric==='supporters'?'active':''} aria-pressed={metric==='supporters'} onClick={()=>setMetric('supporters')}>助力人数</button>
      </div>
      <p className="insight-current">{plot.peak&&<span title={dateTime(plot.peak[0]/1000)}>区间峰值 <strong>{number(plot.peak[1])}{unit}</strong> · {clock(plot.peak[0]/1000)}　</span>}当前 <strong>{number(value)}{value!=null&&unit}</strong></p>
      <select value={active} onChange={event=>setRange(event.target.value)} aria-label="历史时间范围">
        {trendRanges.map(([key,label])=><option key={key} value={key} disabled={key==='session'&&!row.room_id}>{label}</option>)}
      </select>
    </div>
    {plot.peak?<TrendChart plot={plot} metric={metric} from={active==='session'?data.from:null} to={active==='session'?data.to:null}/>
      :<p className="no-history">{history.error||(history.loading?'正在读取趋势…':metric==='supporters'?'此范围暂无精确助力人数采样':'暂无有效趋势采样')}</p>}
    {!!tiers.length&&<p className="insight-trend-meta">{tiers.join(' · ')} · 北京时间 · 峰值按当前趋势点标记{history.error&&` · ${history.error}`}</p>}
  </section>;
});

export function StreamerFanClub({id,api,signedIn,onLogin}) {
  const [result,setResult]=useState(null);
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState('');
  async function lookup(){
    setBusy(true);
    setError('');
    try{setResult(await api(`/api/streamers/${id}/fan-club`));}
    catch(failure){setError(failure.message);}
    finally{setBusy(false);}
  }
  return <section className="insight-fan-club" aria-label="粉丝团统计">
    <div className="insight-fan-club-heading">
      <h3>粉丝团</h3>
      {result&&<time className="muted" dateTime={new Date(result.observed_at*1000).toISOString()}
        title={dateTime(result.observed_at)}>查询于 {clock(result.observed_at)}</time>}
      <button type="button" className="secondary" onClick={signedIn?lookup:onLogin} disabled={busy}>
        {busy?'查询中…':!signedIn?'登录后查询':result?'刷新统计':'查询统计'}
      </button>
    </div>
    {result&&<dl className="insight-facts">
      <Fact label="粉丝团总人数" value={number(result.total_members)}/>
      <Fact label="当前点亮人数" value={number(result.lit_members)}/>
    </dl>}
    {error&&<p role="alert" className="form-error">{error}</p>}
  </section>;
}

export function StreamerHistory({row,api}) {
  const [open,setOpen]=useState(false);
  return <details className="insight-history" onToggle={event=>setOpen(event.currentTarget.open)}>
    <summary>直播场次与历史数据</summary>
    {open&&<AudienceDetails key={`${row.id}:${row.room_id||''}`} row={row} api={api}/>}
  </details>;
}
