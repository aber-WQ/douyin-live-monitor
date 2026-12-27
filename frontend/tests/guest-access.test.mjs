import test from 'node:test';
import assert from 'node:assert/strict';
import {ACTIVE_GUEST_STATES,guestAccessLabel,needsGuestVerification} from '../src/guest-access.mjs';

test('local backoff, lightweight check, saving and recovery remain cancellable active stages',()=>{
  for(const s of ['waiting','waiting_backoff','checking','saving','resuming'])assert.equal(ACTIVE_GUEST_STATES.has(s),true);
  assert.equal(guestAccessLabel('waiting_backoff'),'等待退避后核验');assert.equal(ACTIVE_GUEST_STATES.has('verified'),false);
});
test('only explicit single-room challenges get a row shortcut',()=>{
  const row={enabled:true,normal_source:'guest_http',status_check:{error_code:'guest_verification_required'}};
  assert.equal(needsGuestVerification(row,{}),true);
  assert.equal(needsGuestVerification(row,{state:'restricted',restricted_endpoints:{fixed_room:'guest_verification_required'}}),false);
  assert.equal(needsGuestVerification(row,{state:'checking'}),false);
  assert.equal(needsGuestVerification({...row,normal_source:'gift_ws'},{}),false);
  assert.equal(needsGuestVerification({...row,normal_source:'guest_ws',stream_status:'live'},{}),false);
  assert.equal(needsGuestVerification({...row,enabled:false},{}),false);
  assert.equal(needsGuestVerification({...row,status_check:{error_code:'guest_access_limited'}},{state:'restricted'}),false);
  assert.equal(needsGuestVerification({enabled:true,last_error_code:'room_verification_required'},{}),false);
});
