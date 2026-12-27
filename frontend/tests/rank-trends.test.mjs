import test from 'node:test';
import assert from 'node:assert/strict';
import {abnormalGrowth,approximateGrowthAmount,growthIntervals,largestGrowth,measureRankInterval,mergeRankBuckets,rankGrowthRateText,rankMetricSeries,shownGrowth,placeGrowthLabels,topRankPeople} from '../src/rank-trends.mjs';
import {rankReading,storedRankReading} from '../src/rank-reading.mjs';
import {nearestTrendPoint,trendPoints,trendTooltipRows} from '../src/monitoring.mjs';

const hour=3600*100;
const sample=(second,value,source='live')=>[hour+second,value,'',source];
const frame=(second,p,s,room='870')=>[hour+second,room,p,s];
const series=(frames,metric='popularity')=>rankMetricSeries({id:'201',buckets:[[hour,frames]]},metric,hour,'主播');

test('interval measurement snaps to observed values and uses chronological signed net change',()=>{
  const points=series([[3050,10000],[3060,19000],[3070,26000],[3080,25000],[3092.5,20000]]
    .map(([at,value])=>frame(at,sample(at,value),null))).points;
  const [a,,,b,c]=points;
  assert.equal(nearestTrendPoint(points,hour+3055),a);
  assert.equal(nearestTrendPoint(points,hour+3078),b);
  assert.equal(nearestTrendPoint([],hour+3055),null);
  assert.deepEqual(measureRankInterval(points,'popularity',b,a),{seconds:30,gain:15000,speed:500,approximate:false,reason:''});
  assert.deepEqual(measureRankInterval(points,'popularity',b,c),{seconds:12.5,gain:-5000,speed:-400,approximate:false,reason:''});
  assert.match(measureRankInterval(points,'popularity',a,a).reason,/不同的观测点/);
});

test('supports estimated supporter changes while retaining real duration and original endpoint values',()=>{
  const {points}=series([[3050,'2.5万人助力'],[3060,'2.9万人助力'],[3070,'3.2万人助力'],[3080,'3.5万人助力']]
    .map(([at,value])=>frame(at,null,[...sample(at,value),true])), 'supporters');
  const [a,,,b]=points;
  assert.equal(a.approximateLabel,'2.5万人');
  assert.equal(b.approximateLabel,'3.5万人');
  const result=measureRankInterval(points,'supporters',a,b);
  assert.equal(result.gain,10000);
  assert.equal(result.speed,10000/30);
  assert.equal(result.approximate,true);
});

test('growth rates use people per second for precise and estimated supporter counts',()=>{
  assert.equal(rankGrowthRateText(29000/10,'supporters',{approximate:true}),'约 2,900 人/秒');
  assert.equal(rankGrowthRateText(10000/30,'supporters',{approximate:true,signed:true}),'约 +333 人/秒');
  assert.equal(rankGrowthRateText(500.25,'supporters'),'500.25 人/秒');
  assert.equal(rankGrowthRateText(null,'supporters'),'—');
});

test('measurements reject gaps, returning sources, room changes and corrected frozen endpoints',()=>{
  const base=[[2,10000],[5,20000],[8,30000],[11,40000]].map(([at,value])=>frame(at,sample(at,value),null));
  const frozen=series(base).points;
  const [a,,,b]=frozen;
  const candidates=[
    [[base[0],frame(5,null,null),base[2],base[3]],/不连续/],
    [[base[0],frame(5,sample(5,20000,'account'),null),base[2],base[3]],/数据来源/],
    [[base[0],frame(5,sample(5,20000),null,'871'),base[2],base[3]],/跨直播场次/],
    [[frame(2,sample(2,10100),null),...base.slice(1)],/观测已变更/],
  ];
  for(const [frames,reason] of candidates){
    const result=measureRankInterval(series(frames).points,'popularity',a,b);
    assert.equal(result.seconds,9);
    assert.equal(result.gain,null);
    assert.equal(result.speed,null);
    assert.match(result.reason,reason);
  }
  const refreshed=series([...base,frame(14,sample(14,60000),null)]).points;
  assert.equal(measureRankInterval(refreshed,'popularity',a,b).gain,30000);
  assert.equal(a.popularity,10000);
  assert.equal(b.at,hour+11);
});

test('exact zero and approximation are independent; gaps, late replies, and new sessions break trend segments',()=>{
  const frames=[
    frame(1,sample(1,0),sample(1,0)),
    frame(4,sample(4,50000),sample(3,'1.2万人助力')),
    frame(7,null,null,null),
    frame(10,sample(4,50000),sample(9,15000)),
    frame(13,sample(13,1200000),sample(12,15100)),
    frame(14,sample(11,52),sample(11,7)),
    frame(30,sample(30,1230000,'restarted'),sample(30,15200,'restarted')),
    frame(34,sample(34,2000000,'restarted'),sample(34,16200,'restarted')),
    frame(38,sample(38,2300000,'restarted'),sample(38,17200,'restarted'),'999'),
    frame(3601,sample(3601,100),sample(3601,2))
  ];
  const popularity=series(frames),supporters=series(frames,'supporters');
  assert.deepEqual(popularity.points.map(p=>p.popularity),[0,50000,1200000,1230000,2000000,2300000]);
  assert.deepEqual(popularity.points.map(p=>p.breakBefore),[false,false,true,true,false,true]);
  assert.deepEqual(supporters.points.map(p=>p.supporters),[0,12000,15000,15100,15200,16200,17200]);
  assert.equal(supporters.points[1].growthComparable,false);
  assert.equal(trendTooltipRows([supporters],'supporters',hour+3,10,.001)[0].value,null);
  assert.equal(trendTooltipRows([supporters],'supporters',hour+3,10,.001)[0].approximateLabel,'1.2万人');
  assert.equal(trendPoints(popularity.points,'popularity',10).filter(p=>p[1]===null).length,3);
  assert.equal(trendTooltipRows([popularity],'popularity',hour+8,10,.001)[0].value,null);
  assert.equal(trendTooltipRows([popularity],'popularity',hour+1,10,.001)[0].value,0);
  const growth=growthIntervals(popularity.points,'popularity');
  assert(growth.some(event=>event.start===hour+30&&event.end===hour+34));
  assert(growth.every(event=>event.start>=hour+30||event.end<=hour+4));
});

test('the default comparison takes the live top three and chart chooses one largest real rise',()=>{
  const leaders=[4,1,2,3].map(rank=>({rank,anchor_id:String(rank+200),nickname:String(rank)}));
  assert.deepEqual(topRankPeople(leaders,3).map(person=>person.id),['201','202','203']);
  [leaders[0].rank,leaders[1].rank]=[1,4];
  assert.deepEqual(topRankPeople(leaders,3).map(person=>person.id),['204','202','203']);
  const first={id:'204',nickname:'榜首',points:[{at:hour,popularity:1000},{at:hour+3,popularity:101000}]};
  const second={id:'202',nickname:'高增长',points:[{at:hour,popularity:10000},{at:hour+9,popularity:410000}]};
  const events=shownGrowth([first,second],'popularity','largest','');
  assert.equal(events.length,1);
  assert.equal(events[0].id,'202');
  assert.deepEqual(largestGrowth(shownGrowth([first,second],'popularity','per3','')),events);
  assert.equal(shownGrowth([first,second],'popularity','largest','204')[0].id,'204');
});

test('large same-source supporter jumps use rounded endpoints and reject bounds or isolated bin changes',()=>{
  const quantized=(at,value,source='live')=>[...sample(at,value,source),true];
  const create=(timeline)=>series(timeline.map(([second,value,source,room])=>
    frame(second,null,quantized(second,value,source),room)), 'supporters');
  const stable=[[1,'1.1万人助力'],[4,'1.2万人助力'],[7,'1.2万人助力'],[10,'1.3万人助力']];
  assert.deepEqual(growthIntervals(create(stable).points,'supporters'),[]);
  const trajectory=create([...stable,[13,'7.8万人助力'],[16,'7.9万人助力'],
    [19,'10万+人助力'],[22,'62.0万人助力'],[25,'100.1万人助力','different'],
    [48,'120.0万人助力','different'],[51,'170.0万人助力','different','871']]);
  const growth=shownGrowth([trajectory],'supporters','anomaly','');
  assert.equal(growth.length,1);
  assert.deepEqual([growth[0].start,growth[0].end],[hour+10,hour+13]);
  assert.equal(growth[0].gain,65000);
  assert.equal(growth[0].supportedGain,63000);
  assert.equal(approximateGrowthAmount(growth[0].gain,growth[0].quantum),'约 6.5万');
  assert.equal(growth[0].beforeLabel,'1.3万人');
  assert(!trajectory.points.some(point=>point.at===hour+19));
  assert(trajectory.points.find(point=>point.at===hour+22).breakBefore);
  assert.equal(growthIntervals(series([frame(1,null,sample(1,9900)),
    frame(4,null,quantized(4,'4.8万人助力'))],'supporters').points,'supporters')[0].before,9900);
});

test('sub-minute and sustained multi-window growth use real endpoints; correction starts a new run',()=>{
  const points=[[1,1000],[5,1010],[9,1020],[13,1035],[17,1040],[21,1080],[25,1120],
    [30,1200],[37,2000000],[49,4200000],[61,6100000],[73,8400000],[85,10200000],
    [97,12570000],[106,12569500],[110,12600000],[114,12600001],[118,13000000]]
    .map(([at,popularity])=>({at:hour+at,popularity}));
  const events=growthIntervals(points,'popularity');
  assert(events[0].gain>12000000);
  assert(events[0].seconds>60&&events[0].seconds<120);
  assert(events.every(event=>event.end<=hour+97||event.start>=hour+106));
  for(const event of events){
    assert(points.some(p=>p.at===event.start&&p.popularity===event.before));
    assert(points.some(p=>p.at===event.end&&p.popularity===event.after));
  }
  const data=[{id:'201',nickname:'甲',points},{id:'202',nickname:'乙',points}];
  assert.equal(shownGrowth(data,'popularity','each','').length,2);
  assert(shownGrowth(data,'popularity','top3','201').every(event=>event.id==='201'));
  assert.equal(shownGrowth(data,'popularity','off','').length,0);
  assert.deepEqual(growthIntervals([{at:hour,supporters:0},{at:hour+2,supporters:8}],'supporters'),[]);
});

test('each cursor refresh replaces an overlapping bucket and scope never leaks into next hour',()=>{
  const previous={hour_start:hour,series:[{id:'201',buckets:[[hour,['initial']],[hour+10,['old']]]}]};
  const incoming={hour_start:hour,series:[{id:'201',buckets:[[hour+10,['old','append']]]}]};
  assert.deepEqual(mergeRankBuckets(previous,incoming).series[0].buckets,[[hour,['initial']],[hour+10,['old','append']]]);
  const newHour={hour_start:hour+3600,series:[]};
  assert.equal(mergeRankBuckets(previous,newHour),newHour);
});

test('single-row numbers, raw copy, final time and stale lower bounds retain their meanings',()=>{
  assert.equal(rankReading({supporters:0,supporters_at:hour},'supporters').label,'0 人');
  assert.equal(rankReading({supporters:null},'supporters').kind,'unknown');
  const approximate=rankReading({supporters_approx:'1.2万人助力',supporters_approx_at:hour},'supporters');
  assert.equal(approximate.label,'1.2万人');
  assert.equal(approximate.kind,'approximate');
  assert.match(approximate.title,/原始文案 1.2万人助力.*最后有效更新时间/);
  const lower=storedRankReading(sample(1,'1万+人助力'),'supporters');
  assert.equal(lower.kind,'lower_bound');
  assert.equal(lower.stale,true);
  assert.equal(lower.value,null);
  const stale=rankReading({supporters_stale:true,supporters_last_value:13000,supporters_at:hour},'supporters');
  assert.equal(stale.label,'13,000 人');
  assert.equal(stale.stale,true);
});

test('monitor popularity uses an exact observation or an explicit missing value',()=>{
  const approximate={popularity_approx:'当前约3.5万人气值',popularity_approx_at:hour+18};
  const read=row=>rankReading(row,'popularity','popularity',{exactOnly:true});
  assert.equal(read(approximate).label,'—');
  assert.equal(read(approximate).kind,'unknown');
  const last=read({...approximate,popularity_last_value:34402,popularity_value_at:hour+6});
  assert.equal(last.label,'34,402');
  assert.equal(last.stale,true);
  assert.equal(last.at,hour+6);
  const current=read({...approximate,popularity:0,popularity_value_at:hour+21});
  assert.equal(current.label,'0');
  assert.equal(current.stale,false);
  assert.equal(rankReading(approximate,'popularity').kind,'approximate');
});

test('abnormal mode retains all independent verified bursts and excludes ordinary edges',()=>{
  const points=[];
  let supporters=200,popularity=9000;
  for(let second=0;second<3600;second+=3){
    if([90,330,750,1200,1680,2700].includes(second)){
      supporters+=second===1200?135000:26000;
      popularity+=second===1200?18000000:11000000;
    }else{supporters+=18;popularity+=1300;}
    if(second===2025){supporters+=120000;popularity+=40000000;}
    points.push({at:hour+second,supporters,popularity,breakBefore:second===2025});
  }
  for(const metric of ['supporters','popularity']){
    const events=abnormalGrowth(points,metric);
    assert.equal(events.length,6);
    assert(events.every(event=>event.seconds===3));
    assert.equal(events[3].gain,metric==='supporters'?135000:18000000);
    assert.equal(shownGrowth([{id:'201',nickname:'样例',points}],metric,'anomaly','').length,6);
    assert(shownGrowth([{id:'201',nickname:'样例',points}],metric,'per3','').length<=3);
  }
});

test('a thirty-second burst excludes neighboring ordinary growth and a correction',()=>{
  const points=[];
  let value=15000;
  for(let sec=0;sec<180;sec+=6){
    value+=sec>60&&sec<=90?20000:60;
    if(sec===120)value-=25000;
    points.push({at:hour+sec,supporters:value});
  }
  const events=abnormalGrowth(points,'supporters');
  assert.equal(events.length,1);
  assert.equal(events[0].start,hour+60);
  assert.equal(events[0].end,hour+90);
  assert.equal(events[0].gain,100000);
  const steady=points.map((point,index)=>({...point,supporters:index*20000}));
  assert.equal(abnormalGrowth(steady,'supporters').length,0);
  const crowd=Array.from({length:12},(_,n)=>({...events[0],id:String(n),end:hour+1500+n/10}));
  const placed=placeGrowthLabels(crowd,'supporters',hour,hour+3600,1100);
  assert.equal(placed.length,12);
  assert.equal(placed.filter(e=>e.label.show).length,4);
  assert.equal(new Set(placed.filter(e=>e.label.show).map(e=>e.label.distance)).size,4);
});

import {countAxisNumber,rankAxisNumber,trendTick} from '../src/formatting.mjs';
test('narrow online ranges and nearby hourly ranks keep distinct axis labels',()=>{
  assert.equal(countAxisNumber(10467),'10,467');
  assert.equal(rankAxisNumber(10467),'1.0467万');
  for (const format of [countAxisNumber,rankAxisNumber]) {
    for (const start of [9998,10420,99998,4522101,100000000]) {
      const ticks=Array.from({length:8},(_,i)=>start+i);
      assert.equal(new Set(ticks.map(format)).size,ticks.length);
    }
  }
});

test('detail time axis separates short samples and day boundaries in Beijing time',()=>{
  const t=Date.UTC(2026,11,26,11,35,5);
  assert.equal(trendTick(t,70),'19:35:05');
  assert.notEqual(trendTick(t,70),trendTick(t+10000,70));
  assert.notEqual(trendTick(t,604800),trendTick(t+86400000,604800));
});
