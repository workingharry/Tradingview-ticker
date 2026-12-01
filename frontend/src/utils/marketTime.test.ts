import { describe, it, expect } from 'vitest';
import {
  zonedWallToEpoch,
  computeLiveBucket,
  applyMinuteBarToBucket,
  formatMarketTime,
  formatMarketTickMark,
  isCryptoSymbol,
  isUsEquitySymbol,
  getMarketTimeZone,
  alignBarBucket,
  normalizeBarTime
} from './marketTime';

/**
 * Golden reference timestamps (UTC seconds), computed with Python
 * `zoneinfo` against `America/New_York` and UTC. Copied verbatim from
 * `tests/test_section4_bar_time.py`'s `E` dict so the TS port is checked
 * against the exact same fixtures as the legacy `static/app.js`
 * implementation (including the Mar/Nov 2026 US DST transitions).
 */
const E: Record<string, number> = {
  ny_0306_0930: 1772807400,
  ny_0309_0930: 1773063000,
  ny_1102_0930: 1793629800,
  ny_1123_1030: 1795447800,
  ny_1123_1047: 1795448820,
  ny_1123_1130: 1795451400,
  ny_1123_1145: 1795452300,
  ny_1123_1559: 1795467540,
  ny_1123_1530: 1795465800,
  ny_1123_0900: 1795442400,
  ny_1123_1600: 1795467600,
  ny_1123_1045: 1795448700,
  ny_1120_0930: 1795185000,
  ny_1123_1000: 1795446000,
  ny_1123_0930: 1795444200,
  ny_1120_0000: 1795150800,
  ny_1123_0000: 1795410000,
  ny_1123_1630: 1795469400,
  ny_1116_0930: 1794839400,
  ny_1120_1100: 1795190400,
  ny_1122_1200: 1795366800,
  ny_0309_1047: 1773067620,
  ny_0309_1030: 1773066600,
  utc_1123_1547: 1795448820,
  utc_1123_1500: 1795446000,
  utc_1123_1605: 1795449900,
  utc_1123_1600: 1795449600,
  utc_1123_2359: 1795478340,
  utc_1123_0000: 1795392000,
  utc_1124_0001: 1795478460,
  utc_1124_0000: 1795478400,
  utc_1125_1200: 1795608000,
  utc_1123_mon0000: 1795392000
};

function bucket(symbol: string, tf: string, tick: number, last: number | null) {
  return computeLiveBucket({ symbol, timeframe: tf, tickTime: tick, lastBarTime: last });
}

describe('zonedWallToEpoch (DST correctness)', () => {
  it('resolves 09:30 ET correctly before, after, and across the Nov DST transition', () => {
    expect(zonedWallToEpoch(2026, 3, 6, 9, 30, 'America/New_York')).toBe(E.ny_0306_0930);
    expect(zonedWallToEpoch(2026, 3, 9, 9, 30, 'America/New_York')).toBe(E.ny_0309_0930);
    expect(zonedWallToEpoch(2026, 11, 2, 9, 30, 'America/New_York')).toBe(E.ny_1102_0930);
  });
});

describe('isCryptoSymbol / isUsEquitySymbol / getMarketTimeZone', () => {
  it('classifies crypto, US equity, and unprefixed symbols correctly', () => {
    expect(isCryptoSymbol('BINANCE:BTCUSDT')).toBe(true);
    expect(isUsEquitySymbol('BINANCE:BTCUSDT')).toBe(false);
    expect(isUsEquitySymbol('NASDAQ:NVDA')).toBe(true);
    expect(isUsEquitySymbol('NVDA')).toBe(true); // no prefix defaults to US equity
    expect(getMarketTimeZone('NASDAQ:NVDA')).toBe('America/New_York');
    expect(getMarketTimeZone('BINANCE:BTCUSDT')).toBe('UTC');
  });
});

describe('alignBarBucket / normalizeBarTime', () => {
  it('aligns to UTC-anchored buckets for non-session symbols', () => {
    expect(alignBarBucket(E.utc_1123_1547, '1h')).toBe(E.utc_1123_1500);
  });

  it('normalizes seconds, milliseconds, and numeric strings', () => {
    expect(normalizeBarTime(1700000000)).toBe(1700000000); // plain seconds, unchanged
    expect(normalizeBarTime(1700000000 * 1000)).toBe(1700000000); // milliseconds (> 1e11) -> divided by 1000
    expect(normalizeBarTime('1700000000')).toBe(1700000000); // numeric string, seconds
  });
});

describe('computeLiveBucket: US intraday session rules', () => {
  it('buckets 1h from :30, ignoring pre/post-market', () => {
    let r = bucket('NASDAQ:NVDA', '1h', E.ny_1123_1047, E.ny_1123_1030);
    expect([r.action, r.time]).toEqual(['update', E.ny_1123_1030]);

    // Regression: the legacy UTC-rounding bug would snap 11:45 to 11:00; correct is 11:30.
    r = bucket('NASDAQ:NVDA', '1h', E.ny_1123_1145, E.ny_1123_1030);
    expect([r.action, r.time]).toEqual(['new', E.ny_1123_1130]);

    r = bucket('NASDAQ:NVDA', '1h', E.ny_1123_1559, E.ny_1123_1530);
    expect([r.action, r.time]).toEqual(['update', E.ny_1123_1530]);

    r = bucket('NASDAQ:NVDA', '1h', E.ny_1123_0900, E.ny_1123_1530);
    expect([r.action, r.reason]).toEqual(['ignore', 'outside_session']);

    r = bucket('NASDAQ:NVDA', '1h', E.ny_1123_1600, E.ny_1123_1530);
    expect([r.action, r.reason]).toEqual(['ignore', 'outside_session']);

    r = bucket('NASDAQ:NVDA', '5m', E.ny_1123_1047, null);
    expect([r.action, r.time]).toEqual(['new', E.ny_1123_1045]);

    r = bucket('NASDAQ:NVDA', '1h', E.ny_0309_1047, null);
    expect([r.action, r.time]).toEqual(['new', E.ny_0309_1030]);
  });
});

describe('computeLiveBucket: US daily/weekly session rules', () => {
  it('buckets 1D/1W by NY trading day, ignoring after-hours and weekends', () => {
    let r = bucket('NASDAQ:NVDA', '1D', E.ny_1123_1000, E.ny_1120_0930);
    expect([r.action, r.time]).toEqual(['new', E.ny_1123_0930]);

    r = bucket('NASDAQ:NVDA', '1D', E.ny_1123_1559, E.ny_1123_0930);
    expect([r.action, r.time]).toEqual(['update', E.ny_1123_0930]);

    r = bucket('NASDAQ:NVDA', '1D', E.ny_1123_1000, E.ny_1120_0000);
    expect([r.action, r.time]).toEqual(['new', E.ny_1123_0000]);

    r = bucket('NASDAQ:NVDA', '1D', E.ny_1123_1630, E.ny_1123_0930);
    expect([r.action, r.reason]).toEqual(['ignore', 'outside_session']);

    r = bucket('NASDAQ:NVDA', '1D', E.ny_1122_1200, E.ny_1120_0930);
    expect([r.action, r.reason]).toEqual(['ignore', 'outside_session']);

    r = bucket('NASDAQ:NVDA', '1W', E.ny_1120_1100, E.ny_1116_0930);
    expect([r.action, r.time]).toEqual(['update', E.ny_1116_0930]);

    r = bucket('NASDAQ:NVDA', '1W', E.ny_1123_1000, E.ny_1116_0930);
    expect([r.action, r.time]).toEqual(['new', E.ny_1123_0930]);
  });
});

describe('computeLiveBucket: crypto, 1m, and edge cases', () => {
  it('uses UTC for crypto, has no session limit on 1m, and ignores invalid/stale ticks', () => {
    let r = bucket('BINANCE:BTCUSDT', '1h', E.utc_1123_1547, E.utc_1123_1500);
    expect([r.action, r.time]).toEqual(['update', E.utc_1123_1500]);

    r = bucket('BINANCE:BTCUSDT', '1h', E.utc_1123_1605, E.utc_1123_1500);
    expect([r.action, r.time]).toEqual(['new', E.utc_1123_1600]);

    r = bucket('BINANCE:BTCUSDT', '1D', E.utc_1123_2359, E.utc_1123_0000);
    expect([r.action, r.time]).toEqual(['update', E.utc_1123_0000]);

    r = bucket('BINANCE:BTCUSDT', '1D', E.utc_1124_0001, E.utc_1123_0000);
    expect([r.action, r.time]).toEqual(['new', E.utc_1124_0000]);

    r = bucket('NASDAQ:NVDA', '1m', E.ny_1123_1047 + 60, E.ny_1123_1047);
    expect([r.action, r.time]).toEqual(['new', E.ny_1123_1047 + 60]);

    r = bucket('NASDAQ:NVDA', '1m', E.ny_1123_1047 - 60, E.ny_1123_1047);
    expect([r.action, r.reason]).toEqual(['ignore', 'stale']);

    r = bucket('NASDAQ:NVDA', '1m', E.ny_1123_0900, null);
    expect(r.action).toBe('new');

    r = bucket('NASDAQ:NVDA', '1h', 0, null);
    expect([r.action, r.reason]).toEqual(['ignore', 'invalid_time']);

    // Millisecond-precision tick time is normalized the same as seconds.
    r = bucket('NASDAQ:NVDA', '1h', E.ny_1123_1047 * 1000, E.ny_1123_1030);
    expect([r.action, r.time]).toEqual(['update', E.ny_1123_1030]);
  });
});

describe('applyMinuteBarToBucket', () => {
  it('replaces same-minute volume, accumulates across minutes, and never double-counts history', () => {
    const hist = { time: 1000, open: 100, high: 101, low: 99, close: 100.5, volume: 1000 };

    const s1 = applyMinuteBarToBucket(null, {
      bucketTime: 1000,
      timeframe: '5m',
      minute: { time: 1060, open: 100.5, high: 102, low: 100.4, close: 101.8, volume: 10 },
      historyBar: hist
    });
    expect(s1?.volume).toBe(1010);
    expect(s1?.open).toBe(100);
    expect(s1?.high).toBe(102);

    const s2 = applyMinuteBarToBucket(s1, {
      bucketTime: 1000,
      timeframe: '5m',
      minute: { time: 1060, open: 100.5, high: 102.2, low: 100.4, close: 102.1, volume: 25 },
      historyBar: hist
    });
    expect(s2?.volume).toBe(1025); // same minute (1060) replaces, does not add to s1's 10

    const s3 = applyMinuteBarToBucket(s2, {
      bucketTime: 1000,
      timeframe: '5m',
      minute: { time: 1120, open: 102.1, high: 102.3, low: 98.5, close: 99, volume: 5 },
      historyBar: hist
    });
    expect(s3?.volume).toBe(1030); // new minute (1120) accumulates: 1000 + 25 + 5
    expect(s3?.low).toBe(98.5);

    const s4 = applyMinuteBarToBucket(s3, {
      bucketTime: 1000,
      timeframe: '5m',
      minute: { time: 1060, open: 1, high: 1, low: 1, close: 1, volume: 999 },
      historyBar: hist
    });
    expect(s4).toBeNull(); // 1060 is older than the already-applied 1120 minute

    const sNew = applyMinuteBarToBucket(null, {
      bucketTime: 1300,
      timeframe: '5m',
      minute: { time: 1300, open: 103, high: 104, low: 102.5, close: 103.5, volume: 7 },
      historyBar: null
    });
    expect(sNew?.open).toBe(103);
    expect(sNew?.high).toBe(104);
    expect(sNew?.low).toBe(102.5);
    expect(sNew?.volume).toBe(7);

    const sM1 = applyMinuteBarToBucket(null, {
      bucketTime: 1060,
      timeframe: '1m',
      minute: { time: 1060, open: 100, high: 101, low: 99.5, close: 100.7, volume: 60 },
      historyBar: { time: 1060, open: 100, high: 100.9, low: 99.8, close: 100.6, volume: 50 }
    });
    // At the 1m timeframe, history IS the current minute — must not add its volume again.
    expect(sM1?.volume).toBe(60);
  });
});

describe('formatMarketTime / formatMarketTickMark', () => {
  it('formats crosshair/time-axis labels using the symbol market timezone', () => {
    expect(formatMarketTime(E.ny_1123_1047, 'NASDAQ:NVDA', '5m')).toBe('2026-11-23 10:47 ET');
    expect(formatMarketTime(E.ny_1123_0930, 'NASDAQ:NVDA', '1D')).toBe('2026-11-23');
    expect(formatMarketTime(E.ny_1123_0000, 'NASDAQ:NVDA', '1D')).toBe('2026-11-23');
    expect(formatMarketTime(E.utc_1123_1547, 'BINANCE:BTCUSDT', '1h')).toBe('2026-11-23 15:47 UTC');
  });

  it('formats tick-mark labels by type and language, and returns null for non-numeric time', () => {
    expect(formatMarketTickMark(E.ny_1123_1047, 3, 'NASDAQ:NVDA', 'zh')).toBe('10:47');
    expect(formatMarketTickMark(E.ny_1123_0930, 1, 'NASDAQ:NVDA', 'zh')).toBe('11月');
    expect(formatMarketTickMark(E.ny_1123_0930, 1, 'NASDAQ:NVDA', 'en')).toBe('Nov');
    expect(formatMarketTickMark({ year: 2026, month: 11, day: 23 }, 2, 'NASDAQ:NVDA', 'zh')).toBeNull();
  });
});
