"""Bounded heuristics: silence is a recovery hint, never proof of lost gifts."""
QUIET_SECONDS = 180
WINDOW_SECONDS = 1800
COOLDOWN_SECONDS = 600
MAX_ATTEMPTS = 2


def recovery_status(d, attempts, now):
    attempts = sorted(t for t in attempts if 0 <= now-t < WINDOW_SECONDS)
    gift, packet = d.get('last_gift_message_at'), d.get('last_packet_at')
    connected = d.get('connected_at') or 0
    result = {'state': 'waiting_first_gift', 'quiet_seconds': round(max(0, now-gift), 1) if gift else None,
        'automatic_attempts_in_window': len(attempts), 'maximum_attempts': MAX_ATTEMPTS,
        'window_seconds': WINDOW_SECONDS, 'cooldown_seconds': COOLDOWN_SECONDS,
        'quiet_threshold_seconds': QUIET_SECONDS, 'next_automatic_at': None}
    if not gift:
        return result
    # Give a newly opened socket its own observation period, even if the old
    # socket's gift timestamp was retained across an ordinary reconnection.
    eligible = max(gift, connected) + QUIET_SECONDS
    if attempts:
        eligible = max(eligible, attempts[-1] + COOLDOWN_SECONDS)
    if len(attempts) >= MAX_ATTEMPTS:
        eligible = max(eligible, attempts[-MAX_ATTEMPTS] + WINDOW_SECONDS)
    result['next_automatic_at'] = eligible
    if not packet or not 0 <= now-packet <= 30:
        result['state'] = 'waiting_messages'
    elif len(attempts) >= MAX_ATTEMPTS:
        result['state'] = 'attempt_limit'
    elif attempts and now-attempts[-1] < COOLDOWN_SECONDS:
        result['state'] = 'cooldown'
    elif now < eligible:
        result['state'] = 'observing'
    else:
        result['state'] = 'due'
    return result


def recovery_due(d, attempts, now):
    return recovery_status(d, attempts, now)['state'] == 'due'
