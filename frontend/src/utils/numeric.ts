/**
 * Safe numerical helpers.
 *
 * Ported 1:1 from `static/app.js` (Section 4, L2769-2834:
 * `isValidPrice`, `safeNum`, `formatPrice`, `formatVolume`,
 * `getSymbolDisplayName`). Behavior must stay identical to the
 * legacy implementation — these are pure functions with no DOM or
 * chart dependency, so they are a safe first slice to migrate.
 *
 * `getSymbolItem` was intentionally NOT ported here: in `static/app.js`
 * it closes over the global `symbolsList` array. A caller-supplied list
 * version is exported below (`findSymbolItem`) instead of silently
 * reproducing a hidden global dependency.
 */

/** True only for a finite, positive, non-NaN number. */
export function isValidPrice(v: unknown): boolean {
  return typeof v === 'number' && !isNaN(v) && isFinite(v) && v > 0;
}

/**
 * Coerces `val` to a number, returning `fallback` (default 0) for
 * null/undefined/empty-string input or any non-finite result.
 */
export function safeNum(val: unknown, fallback = 0): number {
  if (val === undefined || val === null || val === '') return fallback;
  const n = Number(val);
  return typeof n === 'number' && !isNaN(n) && isFinite(n) ? n : fallback;
}

/**
 * Formats a price for display:
 * - invalid/non-positive -> "--"
 * - symbol containing "BTC" -> fixed 2 decimals with thousands separators
 * - >= 1000 -> fixed 2 decimals with thousands separators
 * - < 0.1 -> fixed 4 decimals
 * - otherwise -> fixed 2 decimals
 */
export function formatPrice(price: unknown, symbol?: string | null): string {
  const n = Number(price);
  if (typeof n !== 'number' || isNaN(n) || !isFinite(n) || n <= 0) return '--';

  if (symbol && symbol.indexOf('BTC') !== -1) {
    return n.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }
  if (n >= 1000) {
    return n.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }
  if (n < 0.1) {
    return n.toFixed(4);
  }
  return n.toFixed(2);
}

/**
 * Formats a volume for display with M/k suffixes:
 * - <= 0 -> "--"
 * - >= 1,000,000 -> "<x>.<xx>M"
 * - >= 1,000 -> "<x>.<x>k"
 * - otherwise -> fixed 2 decimals
 */
export function formatVolume(vol: unknown): string {
  const v = safeNum(vol, 0);
  if (v <= 0) return '--';
  if (v >= 1_000_000) return (v / 1_000_000).toFixed(2) + 'M';
  if (v >= 1_000) return (v / 1_000).toFixed(1) + 'k';
  return v.toFixed(2);
}

/** Strips an exchange prefix (e.g. "AMEX:SPY" -> "SPY"); returns "" for falsy input. */
export function getSymbolDisplayName(symbol: string | null | undefined): string {
  if (!symbol) return '';
  const parts = symbol.split(':');
  return parts.length > 1 ? parts[1] : symbol;
}

/** Minimal shape needed to look a symbol up in a watchlist/symbols list. */
export interface SymbolListItem {
  id: string;
  [key: string]: unknown;
}

/**
 * Caller-supplied-list equivalent of `static/app.js`'s `getSymbolItem`,
 * which reads from the global `symbolsList`. Pass the list explicitly
 * instead of relying on a module-level global.
 */
export function findSymbolItem<T extends SymbolListItem>(symbol: string, list: T[]): T | null {
  for (let i = 0; i < list.length; i++) {
    if (list[i].id === symbol) return list[i];
  }
  return null;
}
