import test from "node:test";
import assert from "node:assert/strict";
import {observationTime, analyzeSeries, localField, parseLocal, percent, signed} from "../src/analysis-view.mjs";

test("分析流量图保留在线断点，只有完整时间桶进入净变化",()=>{
  const data={
    online:[{at:60,online:0,grain:10},{at:120,online:5,grain:10,break:true}],
    intervals:[
      {minute:0,interval_seconds:60,complete:false,online_net:4},
      {minute:60,interval_seconds:60,complete:true,online_net:null},
      {minute:120,interval_seconds:60,complete:true,online_net:0},
    ],
  };
  const {online,extra}=analyzeSeries(data,"flow","online_net");
  assert.deepEqual(online,[[60000,0,10],[90000,null],[120000,5,10]]);
  assert.deepEqual(extra[0].data,[[90000,null,60,60],[150000,0,60,120]]);
});

test("人气票送礼人与助力人数使用独立的时间点，跨小时和缺失分钟断线",()=>{
  const data={
    from:3480,to:3720,online:[],
    tickets:{points:[{at:3480,cumulative_senders:3},{at:3600,cumulative_senders:5}]},
    intervals:[3480,3540,3600,3660].map((minute,i)=>({
      minute,interval_seconds:60,supporters_at:minute+10,supporters:[null,17,0,2][i],
    })),
  };
  const {extra:[people,supporters]}=analyzeSeries(data,"gifts","compare");
  assert.deepEqual(people.data.map(p=>p[1]),[3,null,5]);
  assert.deepEqual(supporters.data.map(p=>p[1]),[17,null,0,2]);
  assert.equal(people.data[0][0],3540000);
  assert.equal(supporters.data[0][0],3550000);
});

test("北京时间筛选保留秒，真实零值与未观测值分开显示",()=>{
  const at=Date.UTC(2026,11,15,16,0,9)/1000;
  assert.equal(localField(at),"2026-12-16T00:00:09");
  assert.equal(parseLocal(localField(at)),at);
  assert.equal(parseLocal(""),null);
  assert.equal(signed(0),"0");
  assert.equal(signed(null),"—");
  assert.equal(percent(0),"0%");
  assert.equal(percent(null),"—");
});

test("viewer time uses actual sampled coverage, preserving zero and rejecting unknown coverage",()=>{
  const summary={online_seconds:90,duration:360,online_average:125.5};
  assert.deepEqual(observationTime(summary),{personMinutes:188.25,coverage:25});
  assert.equal(observationTime({...summary,online_average:0}).personMinutes,0);
  for (const override of [{online_average:null},{online_seconds:0},{online_seconds:361},{duration:null}])
    assert.equal(observationTime({...summary,...override}),null);
});
