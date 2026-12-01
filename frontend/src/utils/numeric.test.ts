import { describe, it, expect } from 'vitest';
import {
  isValidPrice,
  safeNum,
  formatPrice,
  formatVolume,
  getSymbolDisplayName,
  findSymbolItem
} from './numeric';

describe('isValidPrice', () => {
  it('accepts finite positive numbers', () => {
    expect(isValidPrice(1)).toBe(true);
    expect(isValidPrice(0.0001)).toBe(true);
    expect(isValidPrice(123456)).toBe(true);
  });

  it('rejects zero, negative, NaN, Infinity, and non-numbers', () => {
    expect(isValidPrice(0)).toBe(false);
    expect(isValidPrice(-5)).toBe(false);
    expect(isValidPrice(NaN)).toBe(false);
    expect(isValidPrice(Infinity)).toBe(false);
    expect(isValidPrice('100')).toBe(false);
    expect(isValidPrice(null)).toBe(false);
    expect(isValidPrice(undefined)).toBe(false);
  });
});

describe('safeNum', () => {
  it('returns the coerced number for valid finite input', () => {
    expect(safeNum(42)).toBe(42);
    expect(safeNum('42')).toBe(42);
    expect(safeNum('3.14')).toBe(3.14);
  });

  it('falls back to 0 by default for null/undefined/empty string', () => {
    expect(safeNum(null)).toBe(0);
    expect(safeNum(undefined)).toBe(0);
    expect(safeNum('')).toBe(0);
  });

  it('respects a custom fallback', () => {
    expect(safeNum(null, -1)).toBe(-1);
    expect(safeNum('not a number', 99)).toBe(99);
  });

  it('falls back for non-finite coercions', () => {
    expect(safeNum('abc', 7)).toBe(7);
    expect(safeNum(NaN, 7)).toBe(7);
  });
});

describe('formatPrice', () => {
  it('returns "--" for invalid or non-positive prices', () => {
    expect(formatPrice(0)).toBe('--');
    expect(formatPrice(-10)).toBe('--');
    expect(formatPrice(NaN)).toBe('--');
    expect(formatPrice('abc')).toBe('--');
  });

  it('formats BTC-suffixed symbols with thousands separators and 2 decimals', () => {
    expect(formatPrice(65432.1, 'BINANCE:BTCUSDT')).toBe('65,432.10');
  });

  it('formats prices >= 1000 with thousands separators and 2 decimals', () => {
    expect(formatPrice(1234.5, 'AMEX:SPY')).toBe('1,234.50');
  });

  it('formats prices < 0.1 with 4 decimals', () => {
    expect(formatPrice(0.0123)).toBe('0.0123');
  });

  it('formats mid-range prices with 2 decimals', () => {
    expect(formatPrice(42.5)).toBe('42.50');
  });
});

describe('formatVolume', () => {
  it('returns "--" for zero or negative volume', () => {
    expect(formatVolume(0)).toBe('--');
    expect(formatVolume(-100)).toBe('--');
  });

  it('formats millions with an M suffix', () => {
    expect(formatVolume(2_500_000)).toBe('2.50M');
  });

  it('formats thousands with a k suffix', () => {
    expect(formatVolume(1_500)).toBe('1.5k');
  });

  it('formats sub-thousand volumes with 2 decimals', () => {
    expect(formatVolume(42)).toBe('42.00');
  });
});

describe('getSymbolDisplayName', () => {
  it('strips an exchange prefix', () => {
    expect(getSymbolDisplayName('AMEX:SPY')).toBe('SPY');
    expect(getSymbolDisplayName('BINANCE:BTCUSDT')).toBe('BTCUSDT');
  });

  it('returns the symbol unchanged when there is no prefix', () => {
    expect(getSymbolDisplayName('NVDA')).toBe('NVDA');
  });

  it('returns an empty string for falsy input', () => {
    expect(getSymbolDisplayName('')).toBe('');
    expect(getSymbolDisplayName(null)).toBe('');
    expect(getSymbolDisplayName(undefined)).toBe('');
  });
});

describe('findSymbolItem', () => {
  const list = [
    { id: 'NVDA', name: 'Nvidia' },
    { id: 'AMEX:SPY', name: 'SPY ETF' }
  ];

  it('returns the matching item by id', () => {
    expect(findSymbolItem('NVDA', list)).toEqual({ id: 'NVDA', name: 'Nvidia' });
  });

  it('returns null when no item matches', () => {
    expect(findSymbolItem('MISSING', list)).toBeNull();
  });

  it('returns null for an empty list', () => {
    expect(findSymbolItem('NVDA', [])).toBeNull();
  });
});
