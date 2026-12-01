/**
 * Screener export/sort helper functions: CSV field escaping, TradingView
 * symbol formatting, and the row comparator used by column-sort.
 *
 * Ported 1:1 from `static/app.js`'s `escapeCsvField`, `getFormattedTvSymbol`,
 * and the sort comparator embedded in `sortScreenerTable` (Institutional
 * Stock Screener section). Pure functions only — the screener section's
 * DOM/fetch/table-rendering controllers (`runStockScreen`,
 * `renderScreenerTable`, `applyScreenerPreset`, the CSV/TradingView-export
 * download-trigger wrappers, clipboard copy) are NOT migrated here; they
 * need the live app shell for visual verification, same reasoning as the
 * Heatmap/AVWAP partial migrations.
 */

/**
 * Escapes a value for a CSV cell: wraps in quotes, doubles embedded
 * quotes, and prefixes a leading `'` to defuse formula-injection
 * characters (`=`, `+`, `-`, `@`, tab, CR) UNLESS the value is purely
 * numeric (optionally with a trailing `%`), matching `static/app.js`'s
 * `escapeCsvField` exactly (including its `null`/`undefined` -> `""`
 * and finite-number passthrough behavior).
 */
export function escapeCsvField(val: unknown): string {
  if (val === null || val === undefined) return '""';
  if (typeof val === 'number') {
    return isFinite(val) ? String(val) : '""';
  }
  let str = String(val);
  if (/^[=+\-@\t\r]/.test(str)) {
    if (!/^[-+]?\d+(\.\d+)?%?$/.test(str)) {
      str = "'" + str;
    }
  }
  return '"' + str.replace(/"/g, '""') + '"';
}

export interface TvSymbolItem {
  has_prefix?: boolean;
  symbol?: string;
  id?: string;
  export_symbol?: string;
}

/**
 * Resolves the TradingView-exportable ticker for a screener row.
 * When `has_prefix === false` (custom/unlisted tickers), uses the bare
 * symbol (or the part after `:` in `id`) with no exchange prefix;
 * otherwise prefers `export_symbol`, falling back to `id`, then `symbol`.
 */
export function getFormattedTvSymbol(item: TvSymbolItem | null | undefined): string {
  if (!item) return '';
  if (item.has_prefix === false) {
    return item.symbol || (item.id ? item.id.split(':').pop() || '' : '');
  }
  return item.export_symbol || item.id || item.symbol || '';
}

/**
 * Comparator for sorting screener rows by an arbitrary column, matching
 * `sortScreenerTable`'s inline comparator: `null`/`undefined` values
 * always sort to the end regardless of direction; strings compare via
 * `localeCompare`; everything else via numeric subtraction.
 */
export function compareScreenerRows(
  a: Record<string, unknown>,
  b: Record<string, unknown>,
  col: string,
  asc: boolean
): number {
  const va = a[col];
  const vb = b[col];
  if (va === null || va === undefined) return 1;
  if (vb === null || vb === undefined) return -1;
  if (typeof va === 'string') {
    return asc ? va.localeCompare(vb as string) : (vb as string).localeCompare(va);
  }
  return asc ? (va as number) - (vb as number) : (vb as number) - (va as number);
}
