const WINDOWS=[6,15,30,60,120,240,360];
// The board normally refreshes in 3/6/12s. Longer gaps are not evidence of
// continuous growth, even while the last number can still be displayed.
export const RANK_GAP_SECONDS=18;
const LIMITS={popularity:{gain:25000,rate:250},supporters:{gain:100,rate:1}};
export const validAnchor=id=>typeof id==='string'&&/^[1-9][0-9]{0,31}$/.test(id);

export function topRankPeople(rows,count){
  const seen=new Set();
  return rows.filter(row=>validAnchor(row.anchor_id)&&Number.isInteger(row.rank)&&row.rank>0&&row.rank<=count)
    .sort((a,b)=>a.rank-b.rank)
    .filter(row=>!seen.has(row.anchor_id)&&seen.add(row.anchor_id))
    .slice(0,count).map(row=>({id:row.anchor_id,nickname:row.nickname}));
}

function supporterApproximation(raw){
  const match=typeof raw==='string'&&/^([0-9]+)(?:\.([0-9]+))?([万亿])人助力$/.exec(raw);
  if(!match)return null;
  const [,whole,fraction='',unit]=match;
  const scale=unit==='万'?4:8;
  if(fraction.length>scale)return null;
  const value=Number(whole+fraction.padEnd(scale,'0'));
  if(!Number.isSafeInteger(value))return null;
  return {value,quantum:10**(scale-fraction.length),approximateLabel:raw.replace(/助力$/,'')};
}

export function mergeRankBuckets(previous,response){
  if(previous?.hour_start!==response.hour_start)return response;
  const lookup=new Map(previous.series.map(series=>[series.id,series.buckets]));
  return {...response,series:response.series.map(series=>{
    if(!series.buckets.length)return {...series,buckets:lookup.get(series.id)||[]};
    const buckets=new Map(lookup.get(series.id)||[]);
    for(const [bucket,frames] of series.buckets)buckets.set(bucket,frames);
    return {...series,buckets:[...buckets].sort((a,b)=>a[0]-b[0])};
  })};
}

export function rankCursor(history){
  return history?.series.reduce((latest,series)=>Math.max(latest,series.buckets.at(-1)?.[0]||0),0)||0;
}

export function rankMetricSeries({id,buckets=[]},metric,hour,nickname,until=hour+3600){
  const offset=metric==='popularity'?2:3;
  let last=null,room=null,lastPoint=null,missing=true,barrier=hour-1,lastFrame=hour;
  const points=[];
  for(const [,frames] of buckets){
    for(const frame of frames){
      const [observed,roomId]=frame;
      if(observed<lastFrame||observed>=hour+3600||observed>until)continue;
      lastFrame=observed;
      if(roomId!==room){
        missing=true;
        room=roomId;
      }
      const sample=roomId&&frame[offset];
      if(!sample){
        missing=true;
        barrier=Math.max(barrier,observed);
        continue;
      }
      const [at,value,,source,verifiedApproximation]=sample;
      if(!Number.isFinite(at)||at<hour||at>=hour+3600||at>until||at<=barrier||at<=(last?.[0]??0))continue;
      last=sample;
      const approximate=metric==='supporters'?supporterApproximation(value):null;
      if(!approximate&&(!Number.isSafeInteger(value)||value<0)){
        missing=true;
        continue;
      }
      const breakBefore=Boolean(lastPoint&&(missing||roomId!==lastPoint.room_id||source!==lastPoint.source||
        at-lastPoint.at>RANK_GAP_SECONDS));
      lastPoint={at,[metric]:approximate?.value??value,room_id:roomId,source,hour_start:hour,breakBefore,
        ...(approximate&&{quantum:approximate.quantum,approximateLabel:approximate.approximateLabel,
          growthComparable:verifiedApproximation===true})};
      points.push(lastPoint);
      missing=false;
    }
  }
  return {id,nickname,points,last};
}

export function measureRankInterval(points,metric,a,b){
  const [start,end]=a.at<=b.at?[a,b]:[b,a];
  const seconds=end.at-start.at;
  const unavailable=reason=>({seconds,gain:null,speed:null,reason});
  if(seconds<=0)return unavailable('请选择两个不同的观测点。');

  const first=points.findIndex(point=>point.at===start.at);
  const last=points.findIndex(point=>point.at===end.at);
  const matches=(point,selected)=>point?.[metric]===selected[metric]&&point?.source===selected.source&&
    point?.room_id===selected.room_id&&point?.hour_start===selected.hour_start&&point?.approximateLabel===selected.approximateLabel;
  if(first<0||last<=first||!matches(points[first],start)||!matches(points[last],end))
    return unavailable('所选观测已变更或暂不可用，请重新选择。');

  for(let index=first+1;index<=last;index++){
    const before=points[index-1],after=points[index];
    if(after.room_id!==before.room_id)return unavailable('区间跨直播场次，无法比较。');
    if(after.hour_start!==before.hour_start)return unavailable('区间跨统计小时，无法比较。');
    if(after.source!==before.source)return unavailable('区间内数据来源或采集连接发生变化，无法比较。');
    if(after.breakBefore||after.at-before.at>RANK_GAP_SECONDS)
      return unavailable('区间内观测不连续，无法比较。');
  }
  if(!Number.isSafeInteger(start[metric])||!Number.isSafeInteger(end[metric]))
    return unavailable('所选端点缺少有效数值。');
  const gain=end[metric]-start[metric];
  return {seconds,gain,speed:gain/seconds,approximate:Boolean(start.approximateLabel||end.approximateLabel),reason:''};
}

// Use a full displayed step of uncertainty at each soft endpoint. A single
// rounded step is not evidence of a burst or an exact number of people.
const comparableGain=(before,after,metric)=>after[metric]-before[metric]-(before.quantum||0)-(after.quantum||0);

function describeGrowth(before,after,metric){
  const seconds=after.at-before.at,gain=after[metric]-before[metric];
  const quantum=Math.max(before.quantum||0,after.quantum||0);
  return {start:before.at,end:after.at,before:before[metric],after:after[metric],gain,seconds,speed:gain/seconds,
    ...(quantum&&{quantum,beforeLabel:before.approximateLabel,afterLabel:after.approximateLabel,
      supportedGain:Math.max(0,comparableGain(before,after,metric))})};
}

const observedGain=event=>event.supportedGain??event.gain;
const mostGain=(a,b)=>observedGain(b)-observedGain(a)||b.gain-a.gain||a.start-b.start;

function growthRuns(points,metric,closeIdle=true){
  const runs=[],speeds=[];
  let run=[],lastIncrease=0;
  for(const point of points){
    const previous=run.at(-1);
    const seconds=point.at-(previous?.at??0);
    const gain=point[metric]-(previous?.[metric]??0);
    const broken=!previous||point.breakBefore||seconds<=0||seconds>RANK_GAP_SECONDS||gain<0||
      previous.growthComparable===false||point.growthComparable===false;
    if(!broken)speeds.push(Math.max(0,comparableGain(previous,point,metric))/seconds);
    if(broken||(closeIdle&&gain===0&&point.at-lastIncrease>RANK_GAP_SECONDS)){
      if(run.length>1)runs.push(run);
      run=[point];
      lastIncrease=point.at;
    }else{
      run.push(point);
      if(gain>0)lastIncrease=point.at;
    }
  }
  if(run.length>1)runs.push(run);
  speeds.sort((a,b)=>a-b);
  return {runs,typical:speeds.length>=6?speeds[Math.floor(speeds.length/2)]:0};
}

export function growthIntervals(points,metric,largest=false){
  const limits=LIMITS[metric];
  if(!limits)return [];
  const {runs,typical}=growthRuns(points,metric);
  const rateFloor=Math.max(limits.rate,Math.min(typical*1.8,limits.rate*6));
  const candidates=[];
  for(const run of runs){
    const beginnings=WINDOWS.map(()=>0);
    let firstFast=0,lastFast=-Infinity;
    for(let end=1;end<run.length;end++){
      const finish=run[end],previous=run[end-1];
      const stepRate=comparableGain(previous,finish,metric)/(finish.at-previous.at);
      if(stepRate<rateFloor)continue;
      if(previous.at-lastFast>RANK_GAP_SECONDS)firstFast=end-1;
      lastFast=finish.at;
      let lastStart=-1;
      for(let window=0;window<WINDOWS.length;window++){
        while(beginnings[window]<end&&finish.at-run[beginnings[window]].at>WINDOWS[window])beginnings[window]++;
        let start=Math.max(firstFast,beginnings[window]);
        while(start+1<end&&run[start+1][metric]===run[start][metric])start++;
        if(start===lastStart||start===end)continue;
        lastStart=start;
        const change=describeGrowth(run[start],finish,metric);
        const gain=observedGain(change),speed=gain/change.seconds;
        if(change.seconds<2||gain<limits.gain||speed<rateFloor)continue;
        candidates.push({...change,score:gain*Math.log2(1+Math.min(speed/rateFloor,8))});
      }
    }
  }
  candidates.sort(largest?mostGain:(a,b)=>b.score-a.score||mostGain(a,b));
  const selected=[];
  for(const candidate of candidates){
    if(selected.some(interval=>candidate.start<interval.end&&candidate.end>interval.start))continue;
    selected.push(candidate);
    if(selected.length===3)break;
  }
  return selected;
}

export function abnormalGrowth(points,metric){
  const threshold=metric==='supporters'?{gain:2000,rate:150}:metric==='popularity'?{gain:250000,rate:15000}:null;
  if(!threshold)return [];
  const events=[];
  for(const run of growthRuns(points,metric,false).runs){
    const typical=[];
    let event=null,eventStart=null,previousRate=0;
    function finish(){
      if(event&&observedGain(event)>=threshold.gain)events.push(event);
      event=null;
      eventStart=null;
    }
    for(let i=1;i<run.length;i++){
      const [before,after]=[run[i-1],run[i]];
      const seconds=after.at-before.at,rate=Math.max(0,comparableGain(before,after,metric))/seconds;
      while(typical.length&&typical[0].at<after.at-180)typical.shift();
      const ordered=typical.map(item=>item.rate).sort((a,b)=>a-b);
      const normal=ordered[Math.floor(ordered.length/2)]||0;
      const floor=Math.max(threshold.rate,normal*6);
      const abrupt=ordered.length>=3&&rate>=Math.max(floor,previousRate*3);
      if(abrupt||event&&rate>=event.floor){
        eventStart??=before;
        const change=describeGrowth(eventStart,after,metric);
        event={...change,score:observedGain(change),floor:event?.floor??floor};
      }else{
        finish();
        typical.push({at:after.at,rate});
      }
      previousRate=rate;
    }
    finish();
  }
  return events;
}

export function shownGrowth(series,metric,mode,focus){
  if(mode==='off')return [];
  const selected=series.filter(item=>!focus||item.id===focus);
  const intervals=selected.flatMap(item=>(mode==='anomaly'?abnormalGrowth(item.points,metric):
    growthIntervals(item.points,metric,mode==='largest').slice(0,mode==='top3'||mode==='per3'?3:1))
    .map(interval=>({...interval,id:item.id,name:item.nickname})));
  if(mode==='top3')return intervals.sort((a,b)=>b.score-a.score).slice(0,3);
  if(mode==='largest')return largestGrowth(intervals);
  return intervals;
}

export function largestGrowth(events){
  return events.length?[events.reduce((best,event)=>mostGain(event,best)<0?event:best)]:[];
}

export function growthDuration(seconds){
  const total=Math.round(seconds);
  const minutes=Math.floor(total/60);
  return (minutes?minutes+'分':'')+(total%60)+'秒';
}

export function growthAmount(amount){
  if(amount<10000)return amount.toLocaleString('zh-CN');
  return (amount/10000).toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2})+'万';
}

export function approximateGrowthAmount(amount,quantum){
  const digits=Math.max(0,Math.round(Math.log10(10000/quantum)));
  const text=amount/10000;
  return `约 ${text.toLocaleString('zh-CN',{maximumFractionDigits:Math.min(5,digits)})}万`;
}

export function rankGrowthRateText(speed,metric,{approximate=false,signed=false}={}){
  if(!Number.isFinite(speed))return '—';
  const maximumFractionDigits=Math.abs(speed)<.01?4:approximate&&Math.abs(speed)>=1?0:2;
  const value=speed.toLocaleString('zh-CN',{maximumFractionDigits,signDisplay:signed?'exceptZero':'auto'});
  return `${approximate?'约 ':''}${value}${metric==='supporters'?' 人':''}/秒`;
}

export {rankAxisNumber} from './formatting.mjs';

export function placeGrowthLabels(events,metric,from,to,width){
  const lanes=Array.from({length:4},()=>[]);
  const plot=Math.max(1,width-124);
  return [...events].sort((a,b)=>b.gain-a.gain||a.end-b.end).map(event=>{
    const unit=metric==='supporters'?'人':'';
    const gain=event.quantum?approximateGrowthAmount(event.gain,event.quantum):growthAmount(event.gain);
    const name=`${growthDuration(event.seconds)}上涨${gain}${unit}`;
    const center=96+(event.end-from)/(to-from)*plot;
    const half=[...name].reduce((length,char)=>length+(char.charCodeAt(0)>127?11:7),14)/2;
    const left=center-half,right=center+half;
    const lane=left<3||right>width-3?-1:lanes.findIndex(labels=>labels.every(([a,b])=>right+5<a||left-5>b));
    if(lane>=0)lanes[lane].push([left,right]);
    return {...event,name,label:{show:lane>=0,distance:5+Math.max(0,lane)*15}};
  });
}
