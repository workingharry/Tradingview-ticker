/**
 * Theme-aware heatmap tile coloring.
 *
 * Ported 1:1 from `static/app.js`'s `getHeatmapColor` (Stock Theme
 * Heatmap section). Pure function — only needs the current theme and the
 * tile's data, no DOM access — so unlike the rest of the heatmap module
 * (fetch/render/modal controllers, which stay in `static/app.js` until a
 * full canvas/DOM port is planned) this slice is safe to migrate now.
 */

export type HeatmapMetric = 'rs' | 'change';

export interface HeatmapColorItem {
  no_data?: boolean;
  rs_rating?: number;
  change_pct?: number;
}

/**
 * Returns the hex color for a heatmap tile.
 *
 * - `no_data` tiles get a neutral gray (lighter in light theme).
 * - `metric === 'rs'`: 5 bands keyed on `rs_rating` (default 50 when
 *   missing), strongest at >=90 down to weakest at <50.
 * - any other metric value: 6 bands keyed on `change_pct` (default 0),
 *   from strong gain (>=3%) to strong loss (<=-3%).
 *
 * Each band has distinct light/dark theme hex values, matching the
 * legacy palette exactly (not derived/computed, to avoid any visual
 * drift from the shipped UI).
 */
export function getHeatmapColor(item: HeatmapColorItem | null | undefined, metric: HeatmapMetric, isLight: boolean): string {
  if (item && item.no_data) {
    return isLight ? '#94a3b8' : '#475569';
  }
  if (metric === 'rs') {
    const rs = typeof item?.rs_rating === 'number' ? item.rs_rating : 50;
    if (rs >= 90) return isLight ? '#1d4ed8' : '#2563eb';
    if (rs >= 80) return isLight ? '#0d9488' : '#059669';
    if (rs >= 65) return isLight ? '#475569' : '#334155';
    if (rs >= 50) return isLight ? '#b45309' : '#d97706';
    return isLight ? '#b91c1c' : '#dc2626';
  }

  const chg = typeof item?.change_pct === 'number' ? item.change_pct : 0;
  if (chg >= 3.0) return isLight ? '#15803d' : '#007a3d';
  if (chg >= 1.5) return isLight ? '#16a34a' : '#0f9d58';
  if (chg > 0.0) return isLight ? '#22c55e' : '#1e7e34';
  if (chg === 0.0) return isLight ? '#64748b' : '#334155';
  if (chg > -1.5) return isLight ? '#f87171' : '#b91c1c';
  if (chg > -3.0) return isLight ? '#ef4444' : '#dc2626';
  return isLight ? '#b91c1c' : '#7f1d1d';
}
