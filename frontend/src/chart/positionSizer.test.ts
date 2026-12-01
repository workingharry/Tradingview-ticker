import { describe, it, expect } from 'vitest';
import {
  calculatePositionMetrics,
  calculateAdr20Percent,
  sanitizeRiskSettings,
  loadRiskSettings,
  saveRiskSettings,
  formatOrderTicket,
  DEFAULT_RISK_SETTINGS
} from './positionSizer';

describe('positionSizer', () => {
  it('calculates standard long trade metrics correctly', () => {
    const res = calculatePositionMetrics({
      accountSize: 100000,
      riskPercent: 1.0,           // $1,000 risk
      maxAllocationPercent: 25.0, // max $25,000
      entryPrice: 100,
      stopPrice: 95,              // $5 risk per share
      targetPrice: 115,           // $15 reward per share -> 3.0 R:R
      adr20Percent: 5.0           // 5% ADR -> stop = 5% -> 1.0x ADR
    });
    expect(res.valid).toBe(true);
    expect(res.side).toBe('LONG');
    expect(res.riskPerShare).toBe(5);
    expect(res.shares).toBe(200);
    expect(res.positionValue).toBe(20000);
    expect(res.allocationPercent).toBe(20);
    expect(res.actualRiskDollars).toBe(1000);
    expect(res.cappedByAllocation).toBe(false);
    expect(res.rrRatio).toBe(3);
    expect(res.adrMultiplier).toBe(1.0);
    expect(res.adrStatus).toBe('ok');
  });

  it('calculates standard short trade metrics correctly', () => {
    const res = calculatePositionMetrics({
      accountSize: 50000,
      riskPercent: 0.5,           // $250 risk
      maxAllocationPercent: 20.0, // max $10,000
      entryPrice: 50,
      stopPrice: 52,              // $2 risk per share
      targetPrice: 44,            // $6 reward per share -> 3.0 R:R
      adr20Percent: 4.0           // stop = 4% -> 1.0x ADR
    });
    expect(res.valid).toBe(true);
    expect(res.side).toBe('SHORT');
    expect(res.riskPerShare).toBe(2);
    expect(res.shares).toBe(125);
    expect(res.actualRiskDollars).toBe(250);
    expect(res.cappedByAllocation).toBe(false);
    expect(res.rrRatio).toBe(3);
    expect(res.adrMultiplier).toBe(1.0);
    expect(res.adrStatus).toBe('ok');
  });

  it('handles division by zero when entry equals stop', () => {
    const res = calculatePositionMetrics({
      accountSize: 100000,
      riskPercent: 1.0,
      maxAllocationPercent: 25.0,
      entryPrice: 100,
      stopPrice: 100,
      targetPrice: 110,
      adr20Percent: 4.0
    });
    expect(res.valid).toBe(false);
    expect(res.shares).toBe(0);
    expect(res.actualRiskDollars).toBe(0);
    expect(res.adrStatus).toBe('none');
    expect(res.reason).toBe('entry_equals_stop');
  });

  it('strictly caps shares to maxAllocationPercent to prevent overleveraged blowup', () => {
    const res = calculatePositionMetrics({
      accountSize: 100000,
      riskPercent: 1.0,           // $1,000 risk
      maxAllocationPercent: 25.0, // max $25,000
      entryPrice: 100,
      stopPrice: 99.80,           // $0.20 risk per share (raw risk shares = 5,000!)
      targetPrice: 105,
      adr20Percent: 4.0
    });
    expect(res.valid).toBe(true);
    expect(res.shares).toBe(250); // Capped at $25,000 / $100 = 250 shares!
    expect(res.cappedByAllocation).toBe(true);
    expect(res.positionValue).toBe(25000);
    expect(res.allocationPercent).toBe(25.0);
    expect(Math.abs(res.actualRiskDollars - 50)).toBeLessThan(1e-4);
  });

  it('triggers tight stop yellow warning when stop distance < 0.5x ADR', () => {
    const res = calculatePositionMetrics({
      accountSize: 100000,
      riskPercent: 1.0,
      maxAllocationPercent: 25.0,
      entryPrice: 100,
      stopPrice: 99.0,            // 1% stop
      targetPrice: 105,
      adr20Percent: 4.0           // 1% / 4% = 0.25x ADR -> tight
    });
    expect(res.valid).toBe(true);
    expect(res.adrStatus).toBe('tight');
    expect(res.adrMultiplier).toBe(0.25);
  });

  it('triggers wide stop red warning when stop distance > 1.5x ADR', () => {
    const res = calculatePositionMetrics({
      accountSize: 100000,
      riskPercent: 1.0,
      maxAllocationPercent: 50.0,
      entryPrice: 100,
      stopPrice: 92.0,            // 8% stop
      targetPrice: 120,
      adr20Percent: 4.0           // 8% / 4% = 2.0x ADR -> wide
    });
    expect(res.valid).toBe(true);
    expect(res.adrStatus).toBe('wide');
    expect(res.adrMultiplier).toBe(2.0);
  });

  // --- Adversarial & Boundary Validation Tests ---

  it('rejects NaN or non-finite inputs without polluting outputs', () => {
    const res = calculatePositionMetrics({
      accountSize: NaN,
      riskPercent: 1.0,
      maxAllocationPercent: 25.0,
      entryPrice: 100,
      stopPrice: 95,
      targetPrice: 110,
      adr20Percent: 4.0
    });
    expect(res.valid).toBe(false);
    expect(res.shares).toBe(0);
    expect(res.reason).toBe('invalid_inputs');

    const res2 = calculatePositionMetrics({
      accountSize: 100000,
      riskPercent: NaN,
      maxAllocationPercent: 25.0,
      entryPrice: 100,
      stopPrice: 95,
      targetPrice: 110,
      adr20Percent: 4.0
    });
    expect(res2.valid).toBe(false);
    expect(res2.shares).toBe(0);
    expect(res2.reason).toBe('invalid_inputs');
  });

  it('rejects negative or zero riskPercent / maxAllocationPercent', () => {
    const res = calculatePositionMetrics({
      accountSize: 100000,
      riskPercent: -1.0,
      maxAllocationPercent: 25.0,
      entryPrice: 100,
      stopPrice: 95,
      targetPrice: 110,
      adr20Percent: 4.0
    });
    expect(res.valid).toBe(false);
    expect(res.reason).toBe('invalid_inputs');

    const resZero = calculatePositionMetrics({
      accountSize: 100000,
      riskPercent: 0,
      maxAllocationPercent: 25.0,
      entryPrice: 100,
      stopPrice: 95,
      targetPrice: 110,
      adr20Percent: 4.0
    });
    expect(resZero.valid).toBe(false);
    expect(resZero.reason).toBe('invalid_inputs');
  });

  it('rejects inverted target price direction (Long target <= entry)', () => {
    const res = calculatePositionMetrics({
      accountSize: 100000,
      riskPercent: 1.0,
      maxAllocationPercent: 25.0,
      entryPrice: 100,
      stopPrice: 95,
      targetPrice: 98, // Inverted: Target below entry on LONG!
      adr20Percent: 4.0
    });
    expect(res.valid).toBe(false);
    expect(res.side).toBe('LONG');
    expect(res.reason).toBe('target_below_or_equal_entry');
  });

  it('rejects inverted target price direction (Short target >= entry)', () => {
    const res = calculatePositionMetrics({
      accountSize: 100000,
      riskPercent: 1.0,
      maxAllocationPercent: 25.0,
      entryPrice: 100,
      stopPrice: 105,
      targetPrice: 102, // Inverted: Target above entry on SHORT!
      adr20Percent: 4.0
    });
    expect(res.valid).toBe(false);
    expect(res.side).toBe('SHORT');
    expect(res.reason).toBe('target_above_or_equal_entry');
  });

  it('marks valid=false when calculated shares is zero due to insufficient risk budget', () => {
    const res = calculatePositionMetrics({
      accountSize: 500,           // Very small account
      riskPercent: 0.5,           // $2.50 max risk dollars
      maxAllocationPercent: 25.0,
      entryPrice: 100,
      stopPrice: 90,              // $10 risk per share -> rawRiskShares = floor(2.5/10) = 0!
      targetPrice: 130,
      adr20Percent: 4.0
    });
    expect(res.valid).toBe(false);
    expect(res.shares).toBe(0);
    expect(res.actualRiskDollars).toBe(0);
    expect(res.reason).toBe('zero_shares_insufficient_budget');
  });

  describe('calculateAdr20Percent', () => {
    it('computes mean (high - low) / low * 100 over last 20 valid bars', () => {
      // 25 bars: first 5 have huge 50% range, last 20 have exact 4.00% range (low=100, high=104)
      const bars = [
        ...Array.from({ length: 5 }, () => ({ high: 150, low: 100 })),
        ...Array.from({ length: 20 }, () => ({ high: 104, low: 100 }))
      ];
      expect(calculateAdr20Percent(bars)).toBe(4.0);
    });

    it('uses available bars when fewer than 20 exist and skips malformed bars', () => {
      const bars = [
        { high: 105, low: 100 }, // 5%
        { high: 95, low: 100 },  // invalid: high < low -> skipped
        { high: 103, low: 100 }, // 3%
        { high: NaN, low: 100 }  // invalid -> skipped
      ];
      expect(calculateAdr20Percent(bars)).toBe(4.0);
    });

    it('returns null when no valid bars exist', () => {
      expect(calculateAdr20Percent([])).toBeNull();
      expect(calculateAdr20Percent([{ high: 10, low: 0 }])).toBeNull();
    });
  });

  describe('RiskSettings persistence & sanitization', () => {
    it('sanitizes out-of-range or non-finite values back to defaults', () => {
      const sanitized = sanitizeRiskSettings({
        accountSize: -500,
        riskPercent: 150,
        maxAllocationPercent: NaN
      });
      expect(sanitized).toEqual(DEFAULT_RISK_SETTINGS);
    });

    it('loads and saves risk settings safely via injected storage', () => {
      const store = new Map<string, string>();
      const mockStorage = {
        getItem: (k: string) => store.get(k) ?? null,
        setItem: (k: string, v: string) => { store.set(k, v); }
      };

      expect(loadRiskSettings(mockStorage)).toEqual(DEFAULT_RISK_SETTINGS);

      saveRiskSettings({ accountSize: 50000, riskPercent: 0.5, maxAllocationPercent: 20 }, mockStorage);
      expect(loadRiskSettings(mockStorage)).toEqual({
        accountSize: 50000,
        riskPercent: 0.5,
        maxAllocationPercent: 20
      });
    });

    it('falls back gracefully if storage throws', () => {
      const brokenStorage = {
        getItem: () => { throw new Error('SecurityError'); },
        setItem: () => { throw new Error('QuotaExceededError'); }
      };
      expect(loadRiskSettings(brokenStorage)).toEqual(DEFAULT_RISK_SETTINGS);
      expect(() => saveRiskSettings(DEFAULT_RISK_SETTINGS, brokenStorage)).not.toThrow();
    });
  });

  describe('formatOrderTicket', () => {
    it('formats a complete copy-ready order ticket for valid trades', () => {
      const state = {
        id: 'rr_1',
        startTime: 100 as any,
        endTime: 200 as any,
        entryPrice: 100,
        stopPrice: 95,
        targetPrice: 115,
        accountSize: 100000,
        riskPercent: 1.0,
        maxAllocationPercent: 25.0,
        adr20Percent: 5.0
      };
      const metrics = calculatePositionMetrics(state);
      const ticket = formatOrderTicket('nvda', state, metrics);

      expect(ticket).toContain('LONG NVDA');
      expect(ticket).toContain('200 sh @ $100.00');
      expect(ticket).toContain('Stop $95.00 (-5.00%)');
      expect(ticket).toContain('Target $115.00 (R:R 3.00)');
      expect(ticket).toContain('Risk $1,000');
      expect(ticket).toContain('1.00×ADR');
    });
  });
});
