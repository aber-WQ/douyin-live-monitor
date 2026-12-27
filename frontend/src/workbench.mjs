import {monitoredPKScore, scoreInteger} from './pk-format.mjs';
import {validSelection} from './preferences.mjs';
import {estimateDiamonds, pricedDiamonds} from './valuation.mjs';
import {observationRate, onlineChange, recentLikeRate} from './session-insights.mjs';

const scoped = (row, field) => row.workbench_metrics?.[field];
const available = (row, field) => row.enabled && !row[`${field}_stale`] ? row[field] : null;
const phase = row => row.pk?.current?.state;
const liveOrder = {live: 1, unknown: 2, offline: 3};
const giftOrder = {collecting: 1, reconnecting: 2, waiting_capacity: 3, waiting_login: 4, waiting_live: 5, disabled: 6};

export const COLUMN_GROUPS = {
  basic: '基础信息', rank: '人气数据', traffic: '流量数据', interaction: '互动数据', gifts: '礼物数据', pk: 'PK 数据',
};

export const COLUMNS = {
  status: {label:'直播状态', group:'basic', width:92, value:row=>row.enabled ? liveOrder[row.stream_status] : 4},
  followers: {label:'粉丝总数', group:'basic', width:90, value:row=>scoped(row,'followers')},
  duration: {label:'已监测时长', group:'basic', width:118, value:row=>scoped(row,'monitor_seconds')},
  followerChange: {label:'粉丝日净变化', group:'basic', width:112, value:row=>scoped(row,'followers_net')},
  popularity: {label:'本小时人气', group:'rank', width:98, value:row=>available(row,'popularity')},
  supporters: {label:'助力人数', group:'rank', width:88, value:row=>available(row,'supporters')},
  hourRank: {label:'小时榜', group:'rank', width:62, value:(row,ranks)=>ranks.hour},
  topRank: {label:'百强榜', group:'rank', width:76, value:(row,ranks)=>ranks.top},
  online: {label:'在线人数', group:'traffic', width:82, value:row=>available(row,'online')},
  average: {label:'平均在线', group:'traffic', width:92, value:row=>scoped(row,'average_online')},
  peak: {label:'在线峰值', group:'traffic', width:80, value:row=>row.stream_status==='live'?row.monitored_online_peak:null},
  onlineChange: {label:'较5分钟前在线', group:'traffic', width:124, value:row=>onlineChange(row)?.delta},
  onlineRate: {label:'在线增长率', group:'traffic', width:104, value:row=>onlineChange(row)?.percent},
  likes: {label:'本场点赞', group:'interaction', width:82, value:row=>!row.session_likes_stale&&row.stream_status==='live'?row.session_likes:null},
  likeSpeed: {label:'点赞速度', group:'interaction', width:106, value:row=>recentLikeRate(row)?.per_minute},
  entrySpeed: {label:'已观测进场速度', group:'interaction', width:126, value:row=>observationRate(scoped(row,'entry_count'),scoped(row,'monitor_seconds'))},
  chats: {label:'已观测弹幕', group:'interaction', width:96, value:row=>scoped(row,'chat_count')},
  entries: {label:'已观测进场', group:'interaction', width:96, value:row=>scoped(row,'entry_count')},
  follows: {label:'已观测关注', group:'interaction', width:96, value:row=>scoped(row,'follow_events')},
  shares: {label:'已观测分享', group:'interaction', width:96, value:row=>scoped(row,'share_events')},
  clubs: {label:'粉丝团加入', group:'interaction', width:96, value:row=>scoped(row,'club_joins')},
  clubUpgrades: {label:'粉丝团升级', group:'interaction', width:96, value:row=>scoped(row,'club_upgrades')},
  giftStatus: {label:'礼物监控', group:'gifts', width:94, value:row=>giftOrder[row.gift_status]},
  gifts: {label:'今日礼物', group:'gifts', width:182},
  giftQuantity: {label:'礼物数量', group:'gifts', width:88, value:row=>row.today_gifts?.quantity},
  diamonds: {label:'已知钻石', group:'gifts', width:94, value:row=>knownDiamonds(row.today_gifts)},
  tickets: {label:'今日人气票', group:'gifts', width:98, value:row=>ticketQuantity(row)},
  giftValue: {label:'今日礼物价值', group:'gifts', width:142, value:row=>row.today_gifts?.counts_need_review?null:knownDiamonds(row.today_gifts)},
  incomeBeforeTax: {label:'税前预计到账', group:'gifts', width:132, value:(row,ranks,valuation)=>incomeEstimate(row,valuation).beforeTax},
  incomeAfterTax: {label:'税后预计到账', group:'gifts', width:132, value:(row,ranks,valuation)=>incomeEstimate(row,valuation).afterTax},
  pkState: {label:'PK 状态', group:'pk', width:78, value:row=>({active:1,finished:2,interrupted:3})[phase(row)]},
  pkScore: {label:'实时 PK 积分', group:'pk', width:103, value:row=>phase(row)==='active'?scoreInteger(monitoredPKScore(row.pk.current).value):null},
  pkRounds: {label:'PK 场次', group:'pk', width:84, value:row=>row.pk?.summary?.rounds},
  pkWins: {label:'PK 胜负平', group:'pk', width:104, value:row=>row.pk?.summary?.wins},
  pkRate: {label:'PK 胜率', group:'pk', width:84, value:row=>row.pk?.summary?.win_rate},
};

function incomeEstimate(row, valuation) {
  const gift = row.today_gifts;
  const value = gift && !gift.counts_need_review ? pricedDiamonds(gift.known_diamonds,gift.quantity,gift.unpriced_quantity) : null;
  return estimateDiamonds(value, valuation);
}

function knownDiamonds(gifts) {
  if (!gifts || gifts.quantity>0 && gifts.quantity===gifts.unpriced_quantity) return null;
  return gifts.known_diamonds;
}

function ticketQuantity(row) {
  const tickets=(row.gifts||[]).filter(gift=>String(gift.gift_name).trim()==='人气票');
  if (row.today_gifts?.counts_need_review||tickets.some(gift=>gift.counts_need_review)) return null;
  return row.today_gifts&&Array.isArray(row.gifts)?tickets.reduce((sum,gift)=>sum+gift.quantity,0):null;
}

export const DEFAULT_COLUMNS=['status','followers','popularity','supporters','hourRank','online','peak','likes','giftStatus','pkState','pkScore','gifts','giftValue'];
// Only first use and explicit reset choose a screen preset. Resizing never
// rewrites the saved order, widths or visibility of a user's columns.
export function initialWorkspace(width){
  if(width>=1710)return {};
  const core=['status','popularity','supporters','online','giftStatus','pkState'];
  if(width>=1010)core.push('hourRank','likes');
  if(width>=1200)core.push('pkScore','peak');
  if(width>=1330)core.push('followers');
  if(width>=1490)core.push('gifts');
  return {columns:DEFAULT_COLUMNS.filter(key=>core.includes(key)),widths:{identity:width<1050?190:210}};
}
export const DEFAULT_RANGES={popularity:'current_hour',supporters:'current_hour',online:'15m'};
export const MODES={combined:'综合模式',focus:'专注监控',boards:'双榜模式'};
export const STATUS_FILTERS={all:'全部状态',live:'在播',offline:'未开播',unknown:'待确认',pk:'PK 中',gift:'礼物监控',favorite:'收藏',paused:'已暂停',attention:'需处理',waiting_capacity:'等待礼物名额'};
export const LAYOUT_KEY='monitor-workbench-v1';

export const clamp = (value,min,max) => Math.min(max,Math.max(min,value));
const rangeValues=new Set(['current_hour','15m','30m','1','6','24','168']);

export function workbenchLayout(saved, legacyFolded=false) {
  const value=saved||{};
  const supplied=Array.isArray(value.columns)?value.columns.filter(key=>Object.hasOwn(COLUMNS,key)):DEFAULT_COLUMNS;
  const columns=[...new Set(supplied)];
  const order=[...new Set([...(Array.isArray(value.order)?value.order:[]).filter(key=>Object.hasOwn(COLUMNS,key)),...columns,...Object.keys(COLUMNS)])];
  const widths={};
  for (const key of ['identity',...Object.keys(COLUMNS)]) {
    if (Number.isFinite(value.widths?.[key])) widths[key]=clamp(Math.round(value.widths[key]),key==='identity'?184:62,key==='identity'?420:420);
  }
  const heights={};
  const collapsed={charts:legacyFolded,focusCharts:true};
  if(typeof value.collapsed?.focusCharts==='boolean')collapsed.focusCharts=value.collapsed.focusCharts;
  for (const key of ['charts','popularity','supporters','online','monitor','hour','top']) {
    if (Number.isFinite(value.heights?.[key])) heights[key]=clamp(Math.round(value.heights[key]),key==='monitor'?164:130,key==='monitor'||key==='hour'||key==='top'?1180:460);
    if (typeof value.collapsed?.[key]==='boolean') collapsed[key]=value.collapsed[key];
  }
  const ranges={...DEFAULT_RANGES};
  for (const key of Object.keys(ranges)) if (rangeValues.has(value.ranges?.[key])) ranges[key]=value.ranges[key];
  const sort=(value.filters?.sort==='identity'||(Object.hasOwn(COLUMNS,value.filters?.sort)&&COLUMNS[value.filters.sort].value))?value.filters.sort:'manual';
  return {...(value.theme?{theme:['light','dark','system'].includes(value.theme)?value.theme:'light'}:{}),
    ...(value.side?{side:['both','trends','ranking'].includes(value.side)?value.side:'both'}:{}),
    ...(Number.isFinite(value.sideWidth)?{sideWidth:clamp(Math.round(value.sideWidth),330,640)}:{}),
    mode:Object.hasOwn(MODES,value.mode)?value.mode:'combined',columns,order,widths,heights,collapsed,ranges,
    chartType:value.chartType==='bar'?'bar':'line',split:Number.isFinite(value.split)?clamp(Math.round(value.split),34,72):60,
    chartSelection:validSelection(value.chartSelection)?value.chartSelection:null, compact:value.compact!==false,
    filters:{query:typeof value.filters?.query==='string'?value.filters.query.slice(0,240):'',
      group:typeof value.filters?.group==='string'?value.filters.group.slice(0,50):'',
      status:Object.hasOwn(STATUS_FILTERS,value.filters?.status)?value.filters.status:'all',sort,
      direction:value.filters?.direction==='asc'?'asc':'desc'}};
}

export function tagsFor(row) {
  if (Array.isArray(row.tags)) return row.tags;
  try {const tags=JSON.parse(row.tags??'[]');return Array.isArray(tags)?tags:[];}
  catch {return [];}
}

export function watchedRanks(boards) {
  const map = field => {
    if (boards?.[`${field}_stale`]||boards?.[`${field}_historical`]) return new Map();
    return new Map((boards?.[field]||[]).filter(row=>Number.isSafeInteger(row.rank)&&row.rank>0&&row.anchor_id)
      .map(row=>[field==='top100'?String(row.anchor_id):`${row.anchor_id}:${row.room_id}`,row.rank]));
  };
  return {hour:map('popularity'),top:map('top100')};
}

export function rowRanks(row,ranks) {
  return {hour:row.enabled&&row.room_id?ranks.hour.get(`${row.anchor_id}:${row.room_id}`):null,
    top:ranks.top.get(String(row.anchor_id))};
}

export function matchesStatus(row,status) {
  switch (status) {
    case 'live': case 'offline': return row.enabled&&row.stream_status===status;
    case 'unknown': return row.enabled&&!['live','offline'].includes(row.stream_status);
    case 'pk': return row.enabled&&phase(row)==='active';
    case 'gift': return row.gift_enabled;
    case 'favorite': return row.favorite;
    case 'attention':return !!(row.enabled&&(row.stream_status==='unknown'||row.gift_status==='waiting_login'||
      row.gift_status==='reconnecting'||(row.stream_status==='live'&&(row.online_stale||row.popularity_stale||row.supporters_stale))));
    case 'paused': return !row.enabled;
    case 'waiting_capacity': return row.gift_status==='waiting_capacity';
    default: return true;
  }
}

export function workbenchRows(rows,filters,ranks,valuation) {
  const needle=filters.query.trim().toLocaleLowerCase();
  const visible=rows.filter(row=>matchesStatus(row,filters.status)&&
    (!filters.group||(filters.group==='ungrouped'?!row.group_name:`group:${row.group_name}`===filters.group))&&
    (!needle||[row.nickname,row.web_rid,row.group_name,row.note,...tagsFor(row)].some(value=>String(value??'').toLocaleLowerCase().includes(needle))));
  if (filters.sort==='manual') return visible;
  const value=filters.sort==='identity'?row=>row.nickname:row=>COLUMNS[filters.sort].value(row,rowRanks(row,ranks),valuation);
  return visible.map(row=>[row,value(row)]).sort((a,b)=>{
    const left=a[1],right=b[1];
    if (left==null||right==null) return Number(left==null)-Number(right==null);
    const result=typeof left==='string'?left.localeCompare(right,'zh-CN'):(left>right)-(left<right);
    return filters.direction==='asc'?result:-result;
  }).map(([row])=>row);
}
