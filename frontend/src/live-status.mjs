const transient=new Set(['room_response_empty','room_metadata_unavailable','room_status_unknown','offline_unconfirmed','ReadTimeout','ConnectTimeout','ConnectionError','TimeoutError']);
const confirmedText=value=>value==='live'?'直播中':value==='offline'?'未开播':null;

export function giftCollectionPlaceholder(row){
 if(row.gift_status==='disabled')return '今日暂无已监测记录';
 if(row.gift_status==='waiting_live')return '等待开播后采集';
 if(row.gift_status==='waiting_login')return '等待登录后采集礼物';
 if(row.gift_status==='waiting_capacity')return '等待礼物名额';
 if(row.gift_status==='paused')return '监控已暂停';
 if(row.status==='live')return '等待收到礼物';
 if(row.status==='offline')return '今日暂无已监测记录';
 if(row.status==='paused')return '监控已暂停';
 if(row.status==='waiting_login')return '登录后开始采集';
 if(row.status==='waiting_capacity')return '等待名额，尚未采集';
 if(row.status==='checking')return row.status_check?.error_code?'资料暂缺，尚未连接':'确认开播状态中';
 return '尚未建立采集连接';
}

export function liveStateLabel(row){
 const c=row.status_check||{};
 if(row.stream_status==='live')return c.using_last_confirmation?'最近确认直播中':'直播中';
 if(row.stream_status==='offline')return c.using_last_confirmation?'最近确认未开播':row.status_text==='已下播'?'已下播':'未开播';
 const last=confirmedText(c.last_confirmed_status);
 if(transient.has(c.error_code))return '状态资料暂缺'+(last?` · 上次${last}`:'');
 return '直播状态待确认';
}

export function liveCheckLabel(row,now){
 const c=row.status_check||{};
 const age=at=>Math.max(0,Math.floor(now-at));
 const elapsed=at=>age(at)<60?`${age(at)}秒前`:`${Math.floor(age(at)/60)}分钟前`;
 if(c.checking)return '正在检查开播状态';
 if(c.source==='messages'&&c.checked_at&&now-c.checked_at<=60)return `状态更新：${elapsed(c.checked_at)} · 消息确认`;
 if(c.source==='connection'&&c.checked_at&&now-c.checked_at<=60)return `状态更新：${elapsed(c.checked_at)} · 连接已建立`;
 if(c.source==='account_status'&&c.checked_at&&now-c.checked_at<=60)return `账号状态确认：${elapsed(c.checked_at)}`;
 if(c.source==='guest_verification'&&c.checked_at&&now-c.checked_at<=60)return `游客核验确认：${elapsed(c.checked_at)}`;
 if(c.deferred_reason==='manual_verification')return '等待本次游客核验协调完成';
 if(c.error_code){
  if(c.using_last_confirmation&&c.checked_at)return `最近确认：${elapsed(c.checked_at)} · ${c.error_code==='room_response_empty'?'本次两来源为空':'本次资料暂缺'}`;
  if(c.checked_at&&confirmedText(c.last_confirmed_status)&&transient.has(c.error_code))return `上次确认：${elapsed(c.checked_at)} · ${c.error_code==='room_response_empty'?'两来源为空':'本次资料暂缺'}`;
  const reason=c.error_code==='login_required'?'登录后自动检查':c.error_code==='http_rate_limited'?'检查受限，等待重试':
   c.error_code==='guest_verification_required'?'游客访问需要平台验证':c.error_code==='guest_access_limited'?'游客访问受限，等待自动重试':
   c.error_code==='room_interface_error'?'平台接口返回异常':c.error_code==='room_verification_required'?'登录会话需要手动验证':c.error_code==='offline_unconfirmed'?'未能确认下播':
    c.error_code==='room_response_empty'?'接口与网页暂未返回资料':c.error_code==='room_metadata_unavailable'?'状态资料暂缺，等待重试':'检查失败，状态待确认';
  const wait=c.next_check_at?Math.max(0,Math.ceil(c.next_check_at-now)):0;
  return reason+(c.last_attempt_at?` · ${elapsed(c.last_attempt_at)}`:'')+(wait?` · ${wait}秒后重试`:'');
 }
 if(c.checked_at)return `状态检查：${elapsed(c.checked_at)}`+(c.source==='room_enter_offline'?' · 接口确认':c.source==='room_page_offline'?' · 网页确认':'');
 return row.enabled?'等待首次状态检查':'已暂停自动检查';
}
