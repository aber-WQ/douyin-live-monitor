export const ACTIVE_GUEST_STATES=new Set(['waiting','waiting_backoff','checking','saving','resuming']);
export function guestAccessLabel(state){
  return {waiting:'等待人工验证',waiting_backoff:'等待退避后核验',checking:'正在轻量核验',saving:'正在保存资料',resuming:'正在恢复监控',verified:'已核验',available:'最近可访问',restricted:'访问受限',failed:'核验未通过',cancelled:'已取消',expired:'需重新核验',saved:'待核验'}[state]||'未核验';
}
export function needsGuestVerification(row,guest){
  if(!row.enabled||row.normal_source==='gift_ws'||(row.normal_source==='guest_ws'&&row.stream_status==='live'))return false;
  if(ACTIVE_GUEST_STATES.has(guest?.state))return false;
  const shared=guest?.restricted_endpoints||{};
  if(['home','room_enter','fixed_room','share','reflow'].some(endpoint=>shared[endpoint]==='guest_verification_required'))return false;
  return [row.status_check?.error_code,row.public_error_code,row.last_error_code].includes('guest_verification_required');
}
