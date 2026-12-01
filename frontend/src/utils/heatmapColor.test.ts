import { describe, it, expect } from 'vitest';
import { getHeatmapColor } from './heatmapColor';

describe('getHeatmapColor', () => {
  it('returns the no-data gray regardless of metric or theme', () => {
    expect(getHeatmapColor({ no_data: true }, 'rs', true)).toBe('#94a3b8');
    expect(getHeatmapColor({ no_data: true }, 'change', false)).toBe('#475569');
  });

  describe('rs metric', () => {
    it('bands rs_rating from strongest (>=90) to weakest (<50)', () => {
      expect(getHeatmapColor({ rs_rating: 95 }, 'rs', true)).toBe('#1d4ed8');
      expect(getHeatmapColor({ rs_rating: 95 }, 'rs', false)).toBe('#2563eb');
      expect(getHeatmapColor({ rs_rating: 85 }, 'rs', true)).toBe('#0d9488');
      expect(getHeatmapColor({ rs_rating: 70 }, 'rs', true)).toBe('#475569');
      expect(getHeatmapColor({ rs_rating: 55 }, 'rs', true)).toBe('#b45309');
      expect(getHeatmapColor({ rs_rating: 30 }, 'rs', true)).toBe('#b91c1c');
    });

    it('defaults rs_rating to 50 when missing', () => {
      expect(getHeatmapColor({}, 'rs', true)).toBe('#b45309'); // 50 falls in the >=50 band
    });

    it('treats boundary values as inclusive on the lower bound', () => {
      expect(getHeatmapColor({ rs_rating: 90 }, 'rs', true)).toBe('#1d4ed8');
      expect(getHeatmapColor({ rs_rating: 80 }, 'rs', true)).toBe('#0d9488');
      expect(getHeatmapColor({ rs_rating: 65 }, 'rs', true)).toBe('#475569');
      expect(getHeatmapColor({ rs_rating: 50 }, 'rs', true)).toBe('#b45309');
    });
  });

  describe('change metric (any non-"rs" metric value)', () => {
    it('bands change_pct from strong gain to strong loss', () => {
      expect(getHeatmapColor({ change_pct: 5 }, 'change', true)).toBe('#15803d');
      expect(getHeatmapColor({ change_pct: 2 }, 'change', true)).toBe('#16a34a');
      expect(getHeatmapColor({ change_pct: 0.5 }, 'change', true)).toBe('#22c55e');
      expect(getHeatmapColor({ change_pct: 0 }, 'change', true)).toBe('#64748b');
      expect(getHeatmapColor({ change_pct: -1 }, 'change', true)).toBe('#f87171');
      expect(getHeatmapColor({ change_pct: -2 }, 'change', true)).toBe('#ef4444');
      expect(getHeatmapColor({ change_pct: -5 }, 'change', true)).toBe('#b91c1c');
    });

    it('uses dark-theme hex values when isLight is false', () => {
      expect(getHeatmapColor({ change_pct: 5 }, 'change', false)).toBe('#007a3d');
      expect(getHeatmapColor({ change_pct: -5 }, 'change', false)).toBe('#7f1d1d');
    });

    it('defaults change_pct to 0 when missing', () => {
      expect(getHeatmapColor({}, 'change', true)).toBe('#64748b');
    });

    it('treats boundary values as inclusive on the lower bound, exclusive at 0', () => {
      expect(getHeatmapColor({ change_pct: 3.0 }, 'change', true)).toBe('#15803d');
      expect(getHeatmapColor({ change_pct: 1.5 }, 'change', true)).toBe('#16a34a');
      expect(getHeatmapColor({ change_pct: 0.0001 }, 'change', true)).toBe('#22c55e');
      expect(getHeatmapColor({ change_pct: -1.5 }, 'change', true)).toBe('#ef4444'); // not > -1.5, falls to next band
      expect(getHeatmapColor({ change_pct: -3.0 }, 'change', true)).toBe('#b91c1c'); // not > -3.0, falls to final band
    });
  });
});
