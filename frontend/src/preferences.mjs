// Browser preferences are optional. Storage failure must never stop monitoring UI.
export const preferenceKeys = ['chart-streamers', 'compact-layout', 'chart-collapsed', 'legacy-notice-hidden', 'monitor-workbench-v1'];
export const validSelection = value => value === null || (Array.isArray(value) && value.length <= 500 && value.every(id => typeof id === 'string' && id.length > 0 && id.length <= 128));
export const validFlag = value => typeof value === 'boolean';

export function readPreference(key, fallback, validate, storage) {
  try {
    const raw = (storage ?? globalThis.localStorage).getItem(key);
    if (raw === null) return fallback;
    const value = JSON.parse(raw);
    return validate(value) ? value : fallback;
  } catch { return fallback; }
}

export function writePreference(key, value, storage) {
  try { (storage ?? globalThis.localStorage).setItem(key, JSON.stringify(value)); return true; }
  catch { return false; }
}

export function resetPreferences(storage) {
  for (const key of preferenceKeys) {
    try { (storage ?? globalThis.localStorage).removeItem(key); } catch { /* Keep the recovery page usable. */ }
  }
}
