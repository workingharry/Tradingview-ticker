import { describe, it, expect } from 'vitest';
import { escapeCsvField, getFormattedTvSymbol, compareScreenerRows } from './screenerExport';

describe('escapeCsvField', () => {
  it('quotes strings containing commas', () => {
    expect(escapeCsvField('Tesla, Inc.')).toBe('"Tesla, Inc."');
  });

  it('doubles embedded quotes', () => {
    expect(escapeCsvField('He said "Hello"')).toBe('"He said ""Hello"""');
  });

  it('returns finite numbers unquoted as strings', () => {
    expect(escapeCsvField(123.45)).toBe('123.45');
  });

  it('returns "" for null, undefined, and non-finite numbers', () => {
    expect(escapeCsvField(null)).toBe('""');
    expect(escapeCsvField(undefined)).toBe('""');
    expect(escapeCsvField(NaN)).toBe('""');
    expect(escapeCsvField(Infinity)).toBe('""');
  });

  it('defuses formula-injection prefixes on non-numeric strings', () => {
    expect(escapeCsvField('=SUM(A1:A2)')).toBe('"\'=SUM(A1:A2)"');
    expect(escapeCsvField('@cmd')).toBe('"\'@cmd"');
  });

  it('does not defuse a string that is purely numeric (with optional %)', () => {
    expect(escapeCsvField('+12.5')).toBe('"+12.5"');
    expect(escapeCsvField('-3%')).toBe('"-3%"');
  });
});

describe('getFormattedTvSymbol', () => {
  it('returns empty string for null/undefined', () => {
    expect(getFormattedTvSymbol(null)).toBe('');
    expect(getFormattedTvSymbol(undefined)).toBe('');
  });

  it('prefers export_symbol, falling back to id then symbol', () => {
    expect(getFormattedTvSymbol({ export_symbol: 'NASDAQ:NVDA', id: 'x', symbol: 'y' })).toBe('NASDAQ:NVDA');
    expect(getFormattedTvSymbol({ id: 'NASDAQ:TSLA', symbol: 'y' })).toBe('NASDAQ:TSLA');
    expect(getFormattedTvSymbol({ symbol: 'LLY' })).toBe('LLY');
  });

  it('strips the exchange prefix for has_prefix === false custom tickers', () => {
    expect(getFormattedTvSymbol({ has_prefix: false, symbol: 'LLY' })).toBe('LLY');
    expect(getFormattedTvSymbol({ has_prefix: false, id: 'CUSTOM:LLY' })).toBe('LLY');
    expect(getFormattedTvSymbol({ has_prefix: false })).toBe('');
  });
});

describe('compareScreenerRows', () => {
  it('sorts nullish values to the end regardless of direction', () => {
    const rows = [{ v: 3 }, { v: null }, { v: 1 }];
    rows.sort((a, b) => compareScreenerRows(a, b, 'v', true));
    expect(rows.map((r) => r.v)).toEqual([1, 3, null]);

    const rowsDesc = [{ v: 3 }, { v: undefined }, { v: 1 }];
    rowsDesc.sort((a, b) => compareScreenerRows(a, b, 'v', false));
    expect(rowsDesc.map((r) => r.v)).toEqual([3, 1, undefined]);
  });

  it('sorts strings via localeCompare', () => {
    const rows = [{ name: 'Nvidia' }, { name: 'Apple' }, { name: 'Tesla' }];
    rows.sort((a, b) => compareScreenerRows(a, b, 'name', true));
    expect(rows.map((r) => r.name)).toEqual(['Apple', 'Nvidia', 'Tesla']);
  });

  it('sorts numbers ascending and descending', () => {
    const rows = [{ v: 5 }, { v: 1 }, { v: 3 }];
    rows.sort((a, b) => compareScreenerRows(a, b, 'v', true));
    expect(rows.map((r) => r.v)).toEqual([1, 3, 5]);

    rows.sort((a, b) => compareScreenerRows(a, b, 'v', false));
    expect(rows.map((r) => r.v)).toEqual([5, 3, 1]);
  });
});
