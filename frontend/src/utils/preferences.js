const STORAGE_KEY = 'netscope_operator_prefs_v1';

export const DEFAULT_PREFERENCES = {
  pollIntervalMs: 5000,
  trendMode: 'link',
};

export function loadPreferences() {
  try {
    const raw = globalThis.localStorage?.getItem(STORAGE_KEY);
    if (!raw) return { ...DEFAULT_PREFERENCES };
    const parsed = JSON.parse(raw);
    const pollIntervalMs = [0, 5000, 15000, 30000].includes(parsed?.pollIntervalMs)
      ? parsed.pollIntervalMs
      : DEFAULT_PREFERENCES.pollIntervalMs;
    const trendMode = ['link', 'directional'].includes(parsed?.trendMode)
      ? parsed.trendMode
      : DEFAULT_PREFERENCES.trendMode;
    return { pollIntervalMs, trendMode };
  } catch {
    return { ...DEFAULT_PREFERENCES };
  }
}

export function savePreferences(next) {
  const merged = {
    ...DEFAULT_PREFERENCES,
    ...loadPreferences(),
    ...next,
  };
  try {
    globalThis.localStorage?.setItem(STORAGE_KEY, JSON.stringify(merged));
  } catch {
    // Ignore storage quota or private-mode restrictions.
  }
  return merged;
}
