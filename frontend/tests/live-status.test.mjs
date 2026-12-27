import test from 'node:test';
import assert from 'node:assert/strict';
import {liveCheckLabel,liveStateLabel,giftCollectionPlaceholder} from '../src/live-status.mjs';

test('public verification and shared backoff never ask for an account login',()=>{
 for(const error_code of ['guest_verification_required','guest_access_limited']){
  const label=liveCheckLabel({stream_status:'unknown',status_check:{error_code,next_check_at:160}},100);
  assert.match(label,/游客/);assert.doesNotMatch(label,/登录/);
 }
 assert.match(liveCheckLabel({status_check:{error_code:'room_verification_required'}},100),/登录会话/);
});

test('state check age is separate from message freshness and distinguishes failures',()=>{
 assert.equal(liveCheckLabel({enabled:true,status_check:{checked_at:92}},100),'状态检查：8秒前');
 assert.equal(liveCheckLabel({status_check:{checked_at:92,source:'messages'}},100),'状态更新：8秒前 · 消息确认');
 assert.equal(liveCheckLabel({status_check:{checked_at:20,last_attempt_at:95,error_code:'offline_unconfirmed'}},100),'未能确认下播 · 5秒前');
 assert.equal(liveCheckLabel({status_check:{checking:true}},100),'正在检查开播状态');
 assert.equal(liveCheckLabel({enabled:false},100),'已暂停自动检查');
});

test('recent confirmation is marked as cached and never described as a new check',()=>{
 const row={stream_status:'offline',status_check:{checked_at:80,error_code:'room_response_empty',using_last_confirmation:true,last_confirmed_status:'offline'}};
 assert.equal(liveStateLabel(row),'最近确认未开播');
 assert.equal(liveCheckLabel(row,100),'最近确认：20秒前 · 本次两来源为空');
});

test('expired or missing confirmation explains absent data without claiming offline',()=>{
 const row={stream_status:'unknown',status_check:{checked_at:20,error_code:'room_response_empty',using_last_confirmation:false,last_confirmed_status:'offline'}};
 assert.equal(liveStateLabel(row),'状态资料暂缺 · 上次未开播');
 assert.equal(liveCheckLabel(row,100),'上次确认：1分钟前 · 两来源为空');
 const first={stream_status:'unknown',status_check:{error_code:'room_response_empty',next_check_at:115}};
 assert.equal(liveStateLabel(first),'状态资料暂缺');
 assert.equal(liveCheckLabel(first,100),'接口与网页暂未返回资料 · 15秒后重试');
});

test('permission and verification failures remain explicit rather than using old status',()=>{
 const row={stream_status:'unknown',status_check:{checked_at:80,error_code:'room_verification_required',using_last_confirmation:false,last_confirmed_status:'offline'}};
 assert.equal(liveStateLabel(row),'直播状态待确认');
 assert.equal(liveCheckLabel(row,100),'登录会话需要手动验证');
});

test('unconnected rooms never imply they are already receiving gifts',()=>{
 assert.equal(giftCollectionPlaceholder({status:'live'}),'等待收到礼物');
 assert.equal(giftCollectionPlaceholder({status:'checking',status_check:{error_code:'room_response_empty'}}),'资料暂缺，尚未连接');
 assert.equal(giftCollectionPlaceholder({status:'waiting_capacity'}),'等待名额，尚未采集');
 assert.equal(giftCollectionPlaceholder({status:'paused'}),'监控已暂停');
});

test('explicit offline API evidence is distinct from unavailable status data',()=>{
 assert.equal(liveCheckLabel({stream_status:'offline',status_check:{checked_at:92,source:'room_enter_offline'}},100),'状态检查：8秒前 · 接口确认');
 assert.equal(liveCheckLabel({stream_status:'offline',status_check:{checked_at:92,source:'room_page_offline'}},100),'状态检查：8秒前 · 网页确认');
 assert.equal(liveCheckLabel({stream_status:'unknown',status_check:{last_attempt_at:95,error_code:'room_metadata_unavailable'}},100),'状态资料暂缺，等待重试 · 5秒前');
});
