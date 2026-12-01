import { describe, it, expect, beforeEach } from 'vitest';
import {
  DEFAULT_AVWAP_CONFIG,
  mergeAvwapConfig,
  loadAvwapConfig,
  saveAvwapConfig,
  buildManualAnchor,
  AVWAP_CONFIG_STORAGE_KEY,
  type AvwapConfig,
  type StorageLike
} from './avwapConfig';

function makeMemoryStorage(): StorageLike & { data: Map<string, string> } {
  const data = new Map<string, string>();
  return {
    data,
    getItem: (key: string) => (data.has(key) ? data.get(key)! : null),
    setItem: (key: string, value: string) => {
      data.set(key, value);
    }
  };
}

describe('mergeAvwapConfig', () => {
  it('returns defaults unchanged for null/undefined input', () => {
    expect(mergeAvwapConfig(null)).toEqual(DEFAULT_AVWAP_CONFIG);
    expect(mergeAvwapConfig(undefined)).toEqual(DEFAULT_AVWAP_CONFIG);
  });

  it('overrides only the keys present in saved, keeping defaults for the rest', () => {
    const merged = mergeAvwapConfig({ anchorMode: 'Swing High', bandMult: 2.5 });
    expect(merged.anchorMode).toBe('Swing High');
    expect(merged.bandMult).toBe(2.5);
    expect(merged.anchorLookback).toBe(DEFAULT_AVWAP_CONFIG.anchorLookback);
    expect(merged.colorAbove).toBe(DEFAULT_AVWAP_CONFIG.colorAbove);
  });

  it('treats an explicit undefined value the same as absent (keeps default)', () => {
    const merged = mergeAvwapConfig({ anchorMode: undefined as unknown as string });
    expect(merged.anchorMode).toBe(DEFAULT_AVWAP_CONFIG.anchorMode);
  });

  it('does not validate types or ranges, matching the legacy unchecked merge', () => {
    const merged = mergeAvwapConfig({ anchorLookback: -5 as unknown as number });
    expect(merged.anchorLookback).toBe(-5);
  });
});

describe('loadAvwapConfig / saveAvwapConfig', () => {
  let storage: StorageLike & { data: Map<string, string> };

  beforeEach(() => {
    storage = makeMemoryStorage();
  });

  it('returns defaults when nothing is stored', () => {
    expect(loadAvwapConfig(storage)).toEqual(DEFAULT_AVWAP_CONFIG);
  });

  it('round-trips a saved config through save then load', () => {
    const custom: AvwapConfig = { ...DEFAULT_AVWAP_CONFIG, anchorMode: 'Swing High', bandMult: 3 };
    saveAvwapConfig(custom, storage);
    expect(storage.data.get(AVWAP_CONFIG_STORAGE_KEY)).toBe(JSON.stringify(custom));
    expect(loadAvwapConfig(storage)).toEqual(custom);
  });

  it('falls back to defaults when stored JSON is corrupt', () => {
    storage.data.set(AVWAP_CONFIG_STORAGE_KEY, '{not valid json');
    expect(loadAvwapConfig(storage)).toEqual(DEFAULT_AVWAP_CONFIG);
  });

  it('merges a partial stored config over defaults on load', () => {
    storage.data.set(AVWAP_CONFIG_STORAGE_KEY, JSON.stringify({ source: 'close' }));
    const loaded = loadAvwapConfig(storage);
    expect(loaded.source).toBe('close');
    expect(loaded.anchorMode).toBe(DEFAULT_AVWAP_CONFIG.anchorMode);
  });
});

describe('buildManualAnchor', () => {
  it('combines date and time with a space', () => {
    expect(buildManualAnchor({ manualAnchorDate: '2026-03-15', manualAnchorTime: '09:30' })).toBe(
      '2026-03-15 09:30'
    );
  });

  it('falls back to the default date when manualAnchorDate is empty', () => {
    expect(buildManualAnchor({ manualAnchorDate: '', manualAnchorTime: '09:30' })).toBe('2026-01-02 09:30');
  });

  it('omits the time segment when manualAnchorTime is empty', () => {
    expect(buildManualAnchor({ manualAnchorDate: '2026-03-15', manualAnchorTime: '' })).toBe('2026-03-15');
  });
});
