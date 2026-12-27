import test from 'node:test';
import assert from 'node:assert/strict';
import {scoreText,scoreCompact,scoreRatio,remainingSeconds,pkSides,scoreCoverage,pkOutcome,monitoredPKScore,pkPhase} from '../src/pk-format.mjs';

test('PK full native integer and Chinese unit share exact BigInt source',()=>{
  assert.equal(scoreText('25311895'),'25,311,895');assert.equal(scoreCompact('25311895'),'2531.19万');
  assert.equal(scoreText('9007199254740993000'),'9,007,199,254,740,993,000');assert.equal(scoreCompact('100000000'),'1.00亿');
  assert.equal(scoreCompact('0'),'0');assert.equal(scoreCompact(null),'—');assert.equal(scoreText('100万+'),'—');
});
test('PK ratios require both exact values and do not assume half of zero',()=>{
  assert.equal(scoreRatio(null,'1'),null);assert.equal(scoreRatio('0','0').percent,null);
  assert.deepEqual(scoreRatio('25311895','20000000'),{percent:55.86,gap:'5,311,895',leader:'left'});
});
test('Precision coverage includes genuinely unscored finished rounds without filling them',()=>{
  assert.equal(scoreCoverage({finished_rounds:10,confirmed_scored_rounds:9}),'精确结算积分 9/10 场');
  assert.equal(scoreCoverage({finished_rounds:2,confirmed_scored_rounds:0}),'精确结算积分 0/2 场');
  for(const s of [null,{}, {finished_rounds:0,confirmed_scored_rounds:0},{finished_rounds:2},{finished_rounds:2,confirmed_scored_rounds:3}])assert.equal(scoreCoverage(s),null);
});
test('PK countdown accounts for native clock offset and never confirms an ending',()=>{
  const record={state:'active',scheduled_end:1060,platform_clock_at:1010,observed_clock_at:1000};
  assert.equal(remainingSeconds(record,1010),40);assert.equal(remainingSeconds(record,1100),0);
  assert.equal(remainingSeconds({...record,state:'finished'},1010),null);
});
test('Native teams retain distinct personal scores and do not sum members',()=>{
  const record={anchor_id:'1',players:[{anchor_id:'1',team_id:'7',score:{value:'4',team_value:'10'}},{anchor_id:'2',team_id:'7',score:{value:'5',team_value:'10'}},{anchor_id:'3',team_id:'8',score:{value:'20',team_value:'20'}}]};
  assert.equal(pkSides(record).length,2);assert.equal(pkSides(record)[0].score,'10');
  record.players[1].score.team_value='9';assert.equal(pkSides(record)[0].score,null);
  record.players.forEach(p=>p.team_id=null);assert.equal(pkSides(record).length,3);
});

test('Cross-room PK shows the same native team score in the row and arena', () => {
  const roomBattle = { score_basis: 'room_battle', state: 'active', anchor_id: '1', own_score: null,
    players: [{ anchor_id: '1', team_id: '7', score: { team_value: '8120000' } },
      { anchor_id: '2', team_id: '8', score: { value: '5', team_value: '9004681' } }] };
  assert.equal(pkPhase(roomBattle), '跨房PK进行中');
  assert.deepEqual(monitoredPKScore(roomBattle), { value: '8120000', display: undefined, team: true });
  assert.deepEqual(pkSides(roomBattle).map(side => side.score), ['8120000', '9004681']);
  assert.equal(monitoredPKScore({ ...roomBattle, score_basis: 'individual', own_score: '5' }).value, '5');
});

test('Live team totals ignore older repetitions and still reject conflicting totals from one observation',()=>{
  const players=[{anchor_id:'1',team_id:'7',score:{value:'1900000',team_value:'4600000',team_observed_at:101}},
    {anchor_id:'2',team_id:'7',score:{value:'2700000',team_value:'4400000',team_observed_at:100}}];
  const record={anchor_id:'1',state:'active',players};
  assert.equal(pkSides(record)[0].score,'4600000');
  players[1].score.team_observed_at=101;
  assert.equal(pkSides(record)[0].score,null);
  players[1].score={value:'2700000',team_display:'落后100万+',team_observed_at:102};
  assert.equal(pkSides(record)[0].score,null);
  assert.equal(pkSides(record)[0].display,'落后100万+');
});

test('Native team grouping fixes own side left, shares color and accepts a sparse total',()=>{
  for(const [left,right] of [[2,2],[3,3],[4,4],[2,3]]){
    const players=Array.from({length:left+right},(_,i)=>({anchor_id:String(i),team_id:i<left?'7':'8',score:{value:'12345'}}));
    players[0].score.team_value='80000';players[left].score.team_value='90000';
    const sides=pkSides({anchor_id:'0',team_mode:1,players:players.toReversed()});
    assert.equal(sides.length,2);assert.equal(sides[0].key,'team:7');assert.equal(sides[0].color,'blue');assert.equal(sides[1].color,'red');
    assert.equal(sides[0].players.length,left);assert.equal(sides[1].players.length,right);assert.equal(sides[0].score,'80000');
  }
});
test('Missing or conflicting teams are explicitly pending, never independent opponents',()=>{
  const record={anchor_id:'1',team_mode:1,players:[{anchor_id:'2',team_id:'8'},{anchor_id:'1'},{anchor_id:'3',team_id:'7',team_conflict:true}]};
  const sides=pkSides(record);assert.equal(sides.length,2);assert.equal(sides[1].pending,true);assert.equal(sides[1].players.length,2);
  assert.ok(sides.every(s=>s.color==='neutral'));assert.ok(sides.every(s=>!s.own));
  assert.equal(pkSides({anchor_id:'1',team_mode:1,players:[{anchor_id:'1'},{anchor_id:'2'}]})[0].pending,true);
});
test('Individual multiplayer is ordered by native placement, unknown ranks stable at the end',()=>{
  const sides=pkSides({anchor_id:'1',players:[{anchor_id:'1',score:{rank:3}},{anchor_id:'2',score:{rank:1}},{anchor_id:'3'},{anchor_id:'4',score:{rank:2}},{anchor_id:'5'}]});
  assert.deepEqual(sides.map(s=>s.key),['2','4','1','3','5']);assert.ok(sides.every(s=>s.ranking));
  assert.equal(sides[2].color,'blue');assert.equal(sides[0].color,'neutral');
});

test('An explicit individual mode is not turned into teams by an auxiliary rank',()=>{
  const sides=pkSides({anchor_id:'1',team_mode:0,players:[{anchor_id:'1',score:{rank:3,team_rank:1}},{anchor_id:'2',score:{rank:1}},{anchor_id:'3',score:{rank:2}}]});
  assert.ok(sides.every(s=>s.ranking));
});

test('History distinguishes missing settlements, evidenced placements and pending wins',()=>{
  const record={anchor_id:'1',state:'finished',finish_observed:true,result:'unknown',team_mode:0,
    players:[{anchor_id:'1',score:{rank:3}},{anchor_id:'2'},{anchor_id:'3'}]};
  assert.equal(pkOutcome(record).label,'第3名');
  assert.equal(pkOutcome({...record,state:'interrupted',finish_observed:false}).label,'未收到结算');
  assert.equal(pkOutcome({...record,team_mode:1}).label,'胜负待确认');
  assert.equal(pkOutcome({...record,players:record.players.slice(0,2)}).label,'胜负待确认');
  assert.equal(pkOutcome({...record,result:'loss'}).label,'负');
  record.players[0].result_conflict=true;
  assert.equal(pkOutcome(record).label,'胜负待确认');
  assert.equal(pkSides(record).at(-1).rank,null);
});
