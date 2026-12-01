/**
 * Anchored VWAP (AVWAP) settings: defaults, sanitized merge, and
 * persistence.
 *
 * Ported 1:1 from `static/app.js`'s `defaultAvwapConfig` constant and
 * `loadSavedAvwapConfig`/`saveAvwapConfig` functions (Anchored VWAP
 * Settings Modal section). This covers only the config data layer —
 * pure defaults/merge plus storage I/O, following the same
 * `StorageLike` injection pattern already used in `positionSizer.ts`.
 *
 * NOT covered by this file (deliberately out of scope for a safe,
 * blind port): the settings modal DOM controller itself —
 * `openAvwapSettingsModal`, `closeAvwapSettingsModal`,
 * `applyAvwapSettingsFromModal`, `resetAvwapSettingsToDefaults`,
 * `switchAvwapTab`, `parseAndApplyPineScript`, and the AVWAP
 * calculation/HUD rendering (`calcAndRenderAvwap`,
 * `updateAvwapHudAndLegend`). Those read/write dozens of DOM element
 * ids directly and call into `window.Indicators.calcAnchoredVWAP` and
 * the drawing canvas — porting them requires the live app shell for
 * visual verification, which is out of reach here.
 */

export interface AvwapConfig {
  anchorMode: string;
  anchorLookback: number;
  gapPctMin: number;
  gapVolMin: number;
  volMaLen: number;
  manualAnchorDate: string;
  manualAnchorTime: string;
  source: string;
  showBands: boolean;
  bandMult: number;
  showAnchorLbl: boolean;
  showTable: boolean;
  displayMode: string;
  colorAbove: string;
  colorBelow: string;
  bandColor: string;
  showBandFill: boolean;
}

export const DEFAULT_AVWAP_CONFIG: AvwapConfig = {
  anchorMode: 'Swing Low',
  anchorLookback: 252,
  gapPctMin: 5.0,
  gapVolMin: 2.0,
  volMaLen: 50,
  manualAnchorDate: '2026-01-02',
  manualAnchorTime: '00:00',
  source: 'hlc3',
  showBands: true,
  bandMult: 1.0,
  showAnchorLbl: true,
  showTable: true,
  displayMode: 'overlay',
  colorAbove: '#26a69a',
  colorBelow: '#ef5350',
  bandColor: '#787b86',
  showBandFill: true
};

export const AVWAP_CONFIG_STORAGE_KEY = 'tv_avwap_config';

export type StorageLike = Pick<Storage, 'getItem' | 'setItem'>;

function resolveStorage(storage?: StorageLike): StorageLike | null {
  if (storage) return storage;
  try {
    if (typeof globalThis !== 'undefined' && 'localStorage' in globalThis && globalThis.localStorage) {
      return globalThis.localStorage;
    }
  } catch {
    return null;
  }
  return null;
}

/**
 * Merges a partial/unknown saved config over the defaults, key by key
 * (a saved value of `undefined` falls back to the default for that key —
 * matching the legacy per-key `!== undefined` check exactly). Unlike
 * `positionSizer.ts`'s `sanitizeRiskSettings`, the legacy AVWAP merge
 * does not validate value types/ranges, so this doesn't either.
 */
export function mergeAvwapConfig(saved: Partial<AvwapConfig> | null | undefined): AvwapConfig {
  const merged = { ...DEFAULT_AVWAP_CONFIG };
  for (const key of Object.keys(DEFAULT_AVWAP_CONFIG) as (keyof AvwapConfig)[]) {
    const savedValue = saved?.[key];
    if (savedValue !== undefined) {
      (merged as Record<string, unknown>)[key] = savedValue;
    }
  }
  return merged;
}

/**
 * Loads the persisted AVWAP config, merged over defaults. Swallows
 * storage/parse errors the same way the legacy `localStorage.getItem` +
 * `JSON.parse` try/catch did, falling back to defaults on any failure.
 */
export function loadAvwapConfig(storage?: StorageLike): AvwapConfig {
  const store = resolveStorage(storage);
  if (!store) return { ...DEFAULT_AVWAP_CONFIG };
  try {
    const raw = store.getItem(AVWAP_CONFIG_STORAGE_KEY);
    if (!raw) return { ...DEFAULT_AVWAP_CONFIG };
    const parsed = JSON.parse(raw);
    return mergeAvwapConfig(parsed);
  } catch {
    return { ...DEFAULT_AVWAP_CONFIG };
  }
}

/**
 * Persists the given AVWAP config as-is (no sanitization — matching
 * the legacy `saveAvwapConfig`, which writes the live `avwapConfig`
 * object verbatim). Swallows storage quota/security errors.
 */
export function saveAvwapConfig(config: AvwapConfig, storage?: StorageLike): void {
  const store = resolveStorage(storage);
  if (!store) return;
  try {
    store.setItem(AVWAP_CONFIG_STORAGE_KEY, JSON.stringify(config));
  } catch {
    // Ignore storage quota or security errors, matching legacy behavior.
  }
}

/** Builds the combined manual-anchor datetime string used by `calcAndRenderAvwap`. */
export function buildManualAnchor(config: Pick<AvwapConfig, 'manualAnchorDate' | 'manualAnchorTime'>): string {
  let manualAnchor = config.manualAnchorDate || '2026-01-02';
  if (config.manualAnchorTime) {
    manualAnchor += ' ' + config.manualAnchorTime;
  }
  return manualAnchor;
}
