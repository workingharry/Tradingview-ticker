/**
 * US equity session-aware bar time bucketing and market time formatting.
 *
 * Ported 1:1 from `static/app.js` Section 3 ("K 棒時間與分桶", L1670-2003).
 * Pure functions, no DOM/global state — safe to migrate ahead of the chart
 * rendering code that consumes them.
 *
 * Behavioral contract (unchanged from the legacy implementation):
 * - US equities (NASDAQ/NYSE/AMEX/ARCA/NYSEARCA/BATS/OTC prefix, or no
 *   prefix at all) bucket against `America/New_York` regular session hours
 *   (09:30-16:00 ET, Mon-Fri). Ticks outside the session are ignored for
 *   any timeframe other than "1m".
 * - Everything else (crypto, or any other prefixed symbol) buckets against
 *   UTC with no session restriction, via `alignBarBucket`.
 * - US market holidays are NOT modeled — only weekday/session-hour rules
 *   apply, matching the legacy `static/app.js` limitation.
 *
 * `window`/`globalThis` registration from the legacy file is intentionally
 * NOT replicated here — this module exports real ES module bindings
 * instead of mutating globals.
 */

export const TF_SECONDS: Record<string, number> = {
  '1m': 60,
  '5m': 300,
  '15m': 900,
  '1h': 3600,
  '1D': 86400,
  '1W': 604800
};

export const MARKET_TZ_NY = 'America/New_York';
const US_SESSION_OPEN_MIN = 570; // 09:30
const US_SESSION_CLOSE_MIN = 960; // 16:00

const WEEKDAYS: Record<string, number> = { Sun: 0, Mon: 1, Tue: 2, Wed: 3, Thu: 4, Fri: 5, Sat: 6 };
const MONTHS_EN = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

const US_EQUITY_PREFIXES: Record<string, boolean> = {
  NASDAQ: true,
  NYSE: true,
  AMEX: true,
  ARCA: true,
  NYSEARCA: true,
  BATS: true,
  OTC: true
};

export interface ZonedParts {
  year: number;
  month: number;
  day: number;
  hour: number;
  minute: number;
  second: number;
  /** 0 = Sunday, per JS Date convention. */
  weekday: number;
}

export interface DateYmd {
  year: number;
  month: number;
  day: number;
}

export type BucketAction = 'update' | 'new' | 'ignore';
export type BucketIgnoreReason =
  | 'invalid_time'
  | 'unknown_timeframe'
  | 'stale'
  | 'outside_session'
  | null;

export interface BucketResult {
  action: BucketAction;
  time: number | null;
  reason: BucketIgnoreReason;
}

export interface LiveBucketParams {
  symbol: string;
  timeframe: string;
  tickTime: number | string;
  lastBarTime: number | string | null;
}

export interface MinuteBar {
  time: number;
  open: number;
  high: number;
  low: number;
  close: number;
  volume?: number;
}

export interface MinuteBucketState {
  bucketTime: number;
  open: number;
  high: number;
  low: number;
  close: number;
  baseVolume: number;
  doneVolume: number;
  minuteTime: number;
  minuteVolume: number;
  volume: number;
}

export interface ApplyMinuteBarParams {
  bucketTime: number;
  timeframe: string;
  minute: MinuteBar;
  historyBar: MinuteBar | null;
}

/**
 * Normalizes a bar timestamp (seconds or milliseconds, number or numeric
 * string) to integer seconds. Returns the original value unchanged (not 0)
 * when it cannot be parsed, matching `static/app.js`'s `normalizeBarTime`.
 */
export function normalizeBarTime(t: number | string): number {
  if (typeof t === 'number') {
    return Math.floor(t > 1e11 ? t / 1000 : t);
  }
  if (typeof t === 'string') {
    const num = Number(t);
    if (!isNaN(num) && num > 0) {
      return Math.floor(num > 1e11 ? num / 1000 : num);
    }
    const d = new Date(t);
    if (!isNaN(d.getTime())) {
      return Math.floor(d.getTime() / 1000);
    }
  }
  return 0;
}

/** UTC-anchored bucket alignment used for non-US-equity symbols (crypto, etc.). */
export function alignBarBucket(barTime: number | string, tf: string): number | string {
  const bt = typeof barTime === 'number' && barTime > 1e11 ? Math.floor(barTime / 1000) : Number(barTime);
  if (!Number.isFinite(bt) || bt <= 0) return barTime;
  if (tf === '1W') {
    // Unix Epoch (1970-01-01) was Thursday. Monday 00:00:00 UTC offset is 3 days (259200 seconds).
    return Math.floor((bt + 259200) / 604800) * 604800 - 259200;
  }
  const tfSec = TF_SECONDS[tf] || 60;
  return Math.floor(bt / tfSec) * tfSec;
}

/** True for Binance-style crypto symbols (`BINANCE:` prefix, or a USDT/BUSD pair). */
export function isCryptoSymbol(symbol: string | null | undefined): boolean {
  const s = String(symbol || '').toUpperCase();
  return s.indexOf('BINANCE:') === 0 || s.indexOf('USDT') !== -1 || s.indexOf('BUSD') !== -1;
}

/**
 * True when US regular-session rules should apply: known US equity
 * exchange prefix, or no prefix at all (unprefixed symbols default to
 * US equity, matching the backend's NASDAQ default).
 */
export function isUsEquitySymbol(symbol: string | null | undefined): boolean {
  const s = String(symbol || '').toUpperCase();
  if (!s || isCryptoSymbol(s)) return false;
  const idx = s.indexOf(':');
  if (idx === -1) return true;
  return US_EQUITY_PREFIXES[s.slice(0, idx)] === true;
}

/** The exchange timezone for a symbol: `America/New_York` for US equities, `UTC` otherwise. */
export function getMarketTimeZone(symbol: string | null | undefined): string {
  return isUsEquitySymbol(symbol) ? MARKET_TZ_NY : 'UTC';
}

/** Normalizes a seconds-or-milliseconds timestamp to integer seconds; `null` if invalid. */
export function normalizeEpoch(t: number | string | null | undefined): number | null {
  const n = typeof t === 'string' && t.trim() !== '' ? Number(t) : (t as number);
  if (typeof n !== 'number' || !isFinite(n) || n <= 0) return null;
  const sec = n > 1e11 ? n / 1000 : n;
  return Math.floor(sec);
}

const zonedFormatterCache = new Map<string, Intl.DateTimeFormat>();

/** Returns the date/time/weekday components of a UTC epoch-seconds value in `tz`. */
export function getZonedParts(epochSec: number, tz: string): ZonedParts {
  const key = tz || 'UTC';
  let fmt = zonedFormatterCache.get(key);
  if (!fmt) {
    fmt = new Intl.DateTimeFormat('en-US', {
      timeZone: key,
      hourCycle: 'h23',
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      weekday: 'short'
    });
    zonedFormatterCache.set(key, fmt);
  }
  const parts = fmt.formatToParts(new Date(epochSec * 1000));
  const out: Record<string, string> = {};
  for (const p of parts) out[p.type] = p.value;
  let hour = parseInt(out.hour, 10);
  if (hour === 24) hour = 0;
  return {
    year: parseInt(out.year, 10),
    month: parseInt(out.month, 10),
    day: parseInt(out.day, 10),
    hour,
    minute: parseInt(out.minute, 10),
    second: parseInt(out.second, 10),
    weekday: WEEKDAYS[out.weekday]
  };
}

/** Converts a wall-clock time in `tz` to UTC epoch seconds, correctly handling DST. */
export function zonedWallToEpoch(
  year: number,
  month: number,
  day: number,
  hour: number,
  minute: number,
  tz: string
): number {
  const wallAsUtc = Date.UTC(year, month - 1, day, hour, minute, 0) / 1000;
  let guess = wallAsUtc;
  for (let i = 0; i < 3; i++) {
    const p = getZonedParts(guess, tz);
    const seenAsUtc = Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute, p.second) / 1000;
    const diff = wallAsUtc - seenAsUtc;
    if (diff === 0) break;
    guess += diff;
  }
  return guess;
}

/** Adds `delta` calendar days (UTC-based) to a y/m/d triple. */
export function addDays(year: number, month: number, day: number, delta: number): DateYmd {
  const d = new Date(Date.UTC(year, month - 1, day) + delta * 86400000);
  return { year: d.getUTCFullYear(), month: d.getUTCMonth() + 1, day: d.getUTCDate() };
}

/** Start-of-year (Jan 1, 00:00 local market time) epoch seconds for `symbol`'s timezone. */
export function computeYtdStart(nowSec: number, symbol: string | null | undefined): number {
  const tz = getMarketTimeZone(symbol);
  const parts = getZonedParts(nowSec, tz);
  return zonedWallToEpoch(parts.year, 1, 1, 0, 0, tz);
}

/** Sortable integer key (YYYYMMDD) for a y/m/d triple. */
export function dateKey(d: DateYmd): number {
  return d.year * 10000 + d.month * 100 + d.day;
}

function compareBucket(bucket: number, lastBarTime: number | null): BucketResult {
  if (lastBarTime === null) return { action: 'new', time: bucket, reason: null };
  if (bucket === lastBarTime) return { action: 'update', time: bucket, reason: null };
  if (bucket > lastBarTime) return { action: 'new', time: bucket, reason: null };
  return { action: 'ignore', time: null, reason: 'stale' };
}

/**
 * Decides which bar a live tick/minute-bar belongs to for the given
 * timeframe: `update` the last bar, start a `new` one, or `ignore` it
 * (invalid time, older than the last bar, or outside the US regular
 * session for a non-"1m" timeframe).
 */
export function computeLiveBucket(params: LiveBucketParams): BucketResult {
  const p = params || ({} as LiveBucketParams);
  const tf = p.timeframe;
  const t = normalizeEpoch(p.tickTime);
  if (t === null) return { action: 'ignore', time: null, reason: 'invalid_time' };
  if (!TF_SECONDS[tf]) return { action: 'ignore', time: null, reason: 'unknown_timeframe' };
  const last = normalizeEpoch(p.lastBarTime);

  if (tf === '1m') {
    if (last !== null) {
      if (t < last) return { action: 'ignore', time: null, reason: 'stale' };
      if (t < last + 60) return { action: 'update', time: last, reason: null };
      return { action: 'new', time: last + Math.floor((t - last) / 60) * 60, reason: null };
    }
    return { action: 'new', time: Math.floor(t / 60) * 60, reason: null };
  }

  if (!isUsEquitySymbol(p.symbol)) {
    const aligned = alignBarBucket(t, tf);
    return compareBucket(aligned as number, last);
  }

  const tz = MARKET_TZ_NY;
  const tp = getZonedParts(t, tz);
  const minOfDay = tp.hour * 60 + tp.minute;
  if (tp.weekday === 0 || tp.weekday === 6 || minOfDay < US_SESSION_OPEN_MIN || minOfDay >= US_SESSION_CLOSE_MIN) {
    return { action: 'ignore', time: null, reason: 'outside_session' };
  }

  if (tf === '5m' || tf === '15m' || tf === '1h') {
    const tfMin = TF_SECONDS[tf] / 60;
    const startMin = US_SESSION_OPEN_MIN + Math.floor((minOfDay - US_SESSION_OPEN_MIN) / tfMin) * tfMin;
    const bucket = zonedWallToEpoch(tp.year, tp.month, tp.day, Math.floor(startMin / 60), startMin % 60, tz);
    return compareBucket(bucket, last);
  }

  // 1D / 1W: compare NY trading day (1W compares that week's Monday).
  let tickDay: DateYmd = { year: tp.year, month: tp.month, day: tp.day };
  if (tf === '1W') tickDay = addDays(tp.year, tp.month, tp.day, -((tp.weekday + 6) % 7));
  let anchorHour = 9;
  let anchorMinute = 30;
  if (last !== null) {
    const lp = getZonedParts(last, tz);
    let lastDay: DateYmd = { year: lp.year, month: lp.month, day: lp.day };
    if (tf === '1W') lastDay = addDays(lp.year, lp.month, lp.day, -((lp.weekday + 6) % 7));
    if (dateKey(tickDay) === dateKey(lastDay)) return { action: 'update', time: last, reason: null };
    if (dateKey(tickDay) < dateKey(lastDay)) return { action: 'ignore', time: null, reason: 'stale' };
    // Follow the historical bar's timestamp convention (e.g. 09:30 or 00:00 ET)
    // so the new bar aligns with existing history.
    anchorHour = lp.hour;
    anchorMinute = lp.minute;
  }
  const newTime = zonedWallToEpoch(tickDay.year, tickDay.month, tickDay.day, anchorHour, anchorMinute, tz);
  if (last !== null && newTime <= last) return { action: 'ignore', time: null, reason: 'stale' };
  return { action: 'new', time: newTime, reason: null };
}

/**
 * Merges a 1-minute bar into the current-timeframe bucket, accumulating
 * volume correctly. A minute may repeat within itself (volume growing) —
 * same minute replaces, a new minute accumulates. Returns `null` for a
 * minute bar older than the one already applied.
 */
export function applyMinuteBarToBucket(
  prevState: MinuteBucketState | null,
  params: ApplyMinuteBarParams
): MinuteBucketState | null {
  const p = params || ({} as ApplyMinuteBarParams);
  const m = p.minute;
  const bucketTime = p.bucketTime;
  if (!m || typeof bucketTime !== 'number') return null;
  const mVol = typeof m.volume === 'number' && isFinite(m.volume) && m.volume > 0 ? m.volume : 0;

  if (prevState && prevState.bucketTime === bucketTime) {
    const s: MinuteBucketState = {
      bucketTime,
      open: prevState.open,
      high: Math.max(prevState.high, m.high, m.close),
      low: Math.min(prevState.low, m.low, m.close),
      close: m.close,
      baseVolume: prevState.baseVolume,
      doneVolume: prevState.doneVolume,
      minuteTime: prevState.minuteTime,
      minuteVolume: prevState.minuteVolume,
      volume: 0
    };
    if (m.time === prevState.minuteTime) {
      s.minuteVolume = mVol;
    } else if (m.time > prevState.minuteTime) {
      s.doneVolume = prevState.doneVolume + prevState.minuteVolume;
      s.minuteTime = m.time;
      s.minuteVolume = mVol;
    } else {
      return null;
    }
    s.volume = s.baseVolume + s.doneVolume + s.minuteVolume;
    return s;
  }

  const h = p.historyBar;
  const useHistory = Boolean(h && h.time === bucketTime);
  // At the "1m" timeframe, the last history bar IS this same minute — don't double-count its volume.
  const base =
    useHistory && p.timeframe !== '1m' && h && typeof h.volume === 'number' && isFinite(h.volume) && h.volume > 0
      ? h.volume
      : 0;
  const st: MinuteBucketState = {
    bucketTime,
    open: useHistory && h ? h.open : m.open,
    high: useHistory && h ? Math.max(h.high, m.high, m.close) : Math.max(m.high, m.close),
    low: useHistory && h ? Math.min(h.low, m.low, m.close) : Math.min(m.low, m.close),
    close: m.close,
    baseVolume: base,
    doneVolume: 0,
    minuteTime: m.time,
    minuteVolume: mVol,
    volume: 0
  };
  st.volume = st.baseVolume + st.doneVolume + st.minuteVolume;
  return st;
}

function pad2(n: number): string {
  return (n < 10 ? '0' : '') + n;
}

/** Non-epoch chart time values (BusinessDay object or date string) formatted without throwing. */
function formatNonEpochTime(time: unknown): string {
  if (time && typeof time === 'object' && typeof (time as { year?: unknown }).year === 'number') {
    const t = time as { year: number; month: number; day: number };
    return t.year + '-' + pad2(t.month) + '-' + pad2(t.day);
  }
  if (typeof time === 'string') return time;
  return '';
}

/**
 * Crosshair/time-axis label using the symbol's market timezone.
 * "1D"/"1W" show only the date; intraday timeframes add ET/UTC.
 */
export function formatMarketTime(
  epochSec: number | string | null | undefined,
  symbol: string | null | undefined,
  timeframe: string
): string {
  const t = normalizeEpoch(epochSec);
  if (t === null) return formatNonEpochTime(epochSec);
  const tz = getMarketTimeZone(symbol);
  const p = getZonedParts(t, tz);
  const date = p.year + '-' + pad2(p.month) + '-' + pad2(p.day);
  if (timeframe === '1D' || timeframe === '1W') return date;
  return date + ' ' + pad2(p.hour) + ':' + pad2(p.minute) + (tz === 'UTC' ? ' UTC' : ' ET');
}

/**
 * Time-axis tick label (tickMarkType: 0 year, 1 month, 2 day, 3 time,
 * 4 time-with-seconds). Returns `null` for an unparseable timestamp so the
 * chart falls back to its own default formatting.
 */
export function formatMarketTickMark(
  epochSec: unknown,
  tickMarkType: number,
  symbol: string | null | undefined,
  lang: 'zh' | 'en'
): string | null {
  const t = normalizeEpoch(epochSec as number | string | null | undefined);
  if (t === null) return null;
  const p = getZonedParts(t, getMarketTimeZone(symbol));
  if (tickMarkType === 0) return String(p.year);
  if (tickMarkType === 1) return lang === 'en' ? MONTHS_EN[p.month - 1] : p.month + '月';
  if (tickMarkType === 2) return String(p.day);
  if (tickMarkType === 4) return pad2(p.hour) + ':' + pad2(p.minute) + ':' + pad2(p.second);
  return pad2(p.hour) + ':' + pad2(p.minute);
}

/**
 * Builds chart-ready time formatters. `getSymbol`/`getTimeframe`/`getLang`
 * are read on every call so switching symbols/timeframes/language takes
 * effect automatically without rebuilding the chart options.
 */
export function makeChartTimeOptions(
  getSymbol: () => string,
  getTimeframe: () => string,
  getLang: () => 'zh' | 'en' = () => 'zh'
) {
  return {
    timeFormatter: (time: number | string) => formatMarketTime(time, getSymbol(), getTimeframe()),
    tickMarkFormatter: (time: unknown, tickMarkType: number) =>
      formatMarketTickMark(time, tickMarkType, getSymbol(), getLang())
  };
}
