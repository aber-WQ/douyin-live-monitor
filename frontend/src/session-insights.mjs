export function onlineChange(row, minutes = 5) {
  return row.enabled && row.stream_status === 'live' && !row.online_stale ? row.online_changes?.[minutes] : null;
}

export function recentLikeRate(row) {
  return row.enabled && row.stream_status === 'live' && !row.session_likes_stale ? row.recent_likes : null;
}

export function observationRate(count, seconds) {
  return Number.isFinite(count) && count >= 0 && Number.isFinite(seconds) && seconds > 0 ? count * 60 / seconds : null;
}

export function signedMetric(value, digits = 0) {
  if (value == null) return '—';
  return `${value > 0 ? '+' : ''}${value.toLocaleString('zh-CN', {maximumFractionDigits: digits})}`;
}

export function rateText(value) {
  return value == null ? '—' : `${value.toLocaleString('zh-CN', {maximumFractionDigits: 1})}/分`;
}

export function detailTrendData(points, metric, rawBucket = 10) {
  const line = [], resolutions = new Map();
  let previous, peak, last;
  for (const point of points) {
    if (!Object.hasOwn(point, metric)) continue;
    const tier = point.interval_seconds ?? 10;
    const bucket = point.display_bucket ?? (tier === 10 ? rawBucket : tier);
    const within = previous && previous.room_id === point.room_id && previous.tier === tier &&
      (metric === 'online' || previous.hour_start === point.hour_start) &&
      (metric !== 'online' || tier === 10 || point.continuous_from!=null&&previous.continuous_from===point.continuous_from) &&
      !point[`gap_${metric}`] &&
      point.at - previous.at <= Math.max(30, bucket * 2.1);
    if (previous && !within) line.push([(previous.at + point.at) * 500, null]);
    const value = point[metric];
    const sample = [point.at * 1000, value ?? null];
    line.push(sample);
    if (Number.isFinite(value)) {
      if (!peak || value > peak[1]) peak = sample;
      last = sample;
      resolutions.set(tier, Math.max(resolutions.get(tier) ?? 0,bucket));
    }
    previous = {...point,tier};
  }
  return {line, peak, last, resolutions:[...resolutions].sort(([a],[b])=>a-b)};
}
