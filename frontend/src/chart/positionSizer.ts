export interface PositionSizerInput {
  accountSize: number;          // 帳戶淨值 (USD)
  riskPercent: number;          // 單筆最大風險 % (例如 0.5 或 1.0)
  maxAllocationPercent: number; // 單一標的最大倉位上限 % (例如 25 或 100)
  entryPrice: number;
  stopPrice: number;
  targetPrice: number;
  adr20Percent: number;         // 20 日 ADR% (例如 4.5 代表 4.5%)
}

export interface RiskProfileSettings {
  accountSize: number;
  riskPercent: number;
  maxAllocationPercent: number;
}

export const DEFAULT_RISK_SETTINGS: RiskProfileSettings = {
  accountSize: 100000,
  riskPercent: 1.0,
  maxAllocationPercent: 25.0
};

export const RISK_SETTINGS_STORAGE_KEY = 'mst_risk_settings_v1';

export type StorageLike = Pick<Storage, 'getItem' | 'setItem'>;

function resolveStorage(storage?: StorageLike): StorageLike | null {
  if (storage) return storage;
  try {
    if (typeof globalThis !== 'undefined' && 'localStorage' in globalThis && globalThis.localStorage) {
      return globalThis.localStorage;
    }
  } catch {
    return null;
  }
  return null;
}

/** Validates and clamps risk profile settings per field, falling back to safe defaults. */
export function sanitizeRiskSettings(
  raw: Partial<RiskProfileSettings> | null | undefined,
  fallback: RiskProfileSettings = DEFAULT_RISK_SETTINGS
): RiskProfileSettings {
  const accountSize = Number(raw?.accountSize);
  const riskPercent = Number(raw?.riskPercent);
  const maxAllocationPercent = Number(raw?.maxAllocationPercent);

  return {
    accountSize: Number.isFinite(accountSize) && accountSize > 0 ? accountSize : fallback.accountSize,
    riskPercent: Number.isFinite(riskPercent) && riskPercent > 0 && riskPercent <= 100 ? riskPercent : fallback.riskPercent,
    maxAllocationPercent:
      Number.isFinite(maxAllocationPercent) && maxAllocationPercent > 0 && maxAllocationPercent <= 100
        ? maxAllocationPercent
        : fallback.maxAllocationPercent
  };
}

/** Loads persisted risk settings safely without throwing in restricted environments. */
export function loadRiskSettings(storage?: StorageLike): RiskProfileSettings {
  const store = resolveStorage(storage);
  if (!store) return { ...DEFAULT_RISK_SETTINGS };
  try {
    const raw = store.getItem(RISK_SETTINGS_STORAGE_KEY);
    if (!raw) return { ...DEFAULT_RISK_SETTINGS };
    const parsed = JSON.parse(raw);
    return sanitizeRiskSettings(parsed);
  } catch {
    return { ...DEFAULT_RISK_SETTINGS };
  }
}

/** Persists sanitized risk settings safely to storage. */
export function saveRiskSettings(settings: RiskProfileSettings, storage?: StorageLike): RiskProfileSettings {
  const clean = sanitizeRiskSettings(settings);
  const store = resolveStorage(storage);
  if (store) {
    try {
      store.setItem(RISK_SETTINGS_STORAGE_KEY, JSON.stringify(clean));
    } catch {
      // Ignore storage quota or security errors
    }
  }
  return clean;
}

/** Computes 20-day Average Daily Range % using mean ((high - low) / low) * 100 across valid bars. */
export function calculateAdr20Percent(
  bars: ReadonlyArray<{ high?: number; low?: number }>,
  period = 20
): number | null {
  if (!Array.isArray(bars) || bars.length === 0 || !Number.isFinite(period) || period <= 0) {
    return null;
  }

  const validRanges: number[] = [];
  for (let i = bars.length - 1; i >= 0 && validRanges.length < period; i--) {
    const h = Number(bars[i]?.high);
    const l = Number(bars[i]?.low);
    if (Number.isFinite(h) && Number.isFinite(l) && l > 0 && h >= l) {
      validRanges.push(((h - l) / l) * 100);
    }
  }

  if (validRanges.length === 0) return null;
  const meanPct = validRanges.reduce((acc, v) => acc + v, 0) / validRanges.length;
  return Number(meanPct.toFixed(2));
}

/** Formats a copy-ready order ticket summary for the active Risk/Reward setup. */
export function formatOrderTicket(
  symbol: string,
  state: { entryPrice: number; stopPrice: number; targetPrice: number; riskPercent: number },
  metrics: PositionSizerMetrics
): string {
  const cleanSym = (symbol || 'SYMBOL').trim().toUpperCase();
  if (!metrics.valid) {
    return `${cleanSym} | Invalid setup (${metrics.reason || 'invalid_inputs'})`;
  }
  const usdFmt = (n: number) =>
    n.toLocaleString('en-US', { minimumFractionDigits: 0, maximumFractionDigits: 0 });
  const adrPart = metrics.adrMultiplier !== null ? ` | ${metrics.adrMultiplier.toFixed(2)}×ADR` : '';
  const capPart = metrics.cappedByAllocation ? ' [CAP]' : '';
  return (
    `${metrics.side} ${cleanSym} | ` +
    `${metrics.shares} sh @ $${state.entryPrice.toFixed(2)} | ` +
    `Stop $${state.stopPrice.toFixed(2)} (-${metrics.stopPercent.toFixed(2)}%) | ` +
    `Target $${state.targetPrice.toFixed(2)} (R:R ${metrics.rrRatio.toFixed(2)}) | ` +
    `Risk $${usdFmt(metrics.actualRiskDollars)} (${state.riskPercent.toFixed(1)}%) | ` +
    `Pos $${usdFmt(metrics.positionValue)} (${metrics.allocationPercent.toFixed(1)}%${capPart})` +
    adrPart
  );
}

export interface PositionSizerMetrics {
  valid: boolean;
  side: 'LONG' | 'SHORT';
  riskPerShare: number;
  stopPercent: number;
  shares: number;
  positionValue: number;
  allocationPercent: number;
  actualRiskDollars: number;
  cappedByAllocation: boolean;
  rrRatio: number;
  adrMultiplier: number | null;
  adrStatus: 'tight' | 'ok' | 'wide' | 'none';
  reason?: string;
}

export function calculatePositionMetrics(input: PositionSizerInput): PositionSizerMetrics {
  const { accountSize, riskPercent, maxAllocationPercent, entryPrice, stopPrice, targetPrice, adr20Percent } = input;

  // 1. Strict finite & positive numerical validation
  if (
    !Number.isFinite(accountSize) || accountSize <= 0 ||
    !Number.isFinite(riskPercent) || riskPercent <= 0 ||
    !Number.isFinite(maxAllocationPercent) || maxAllocationPercent <= 0 ||
    !Number.isFinite(entryPrice) || entryPrice <= 0 ||
    !Number.isFinite(stopPrice) || stopPrice <= 0 ||
    !Number.isFinite(targetPrice) || targetPrice <= 0
  ) {
    return {
      valid: false,
      side: 'LONG',
      riskPerShare: 0,
      stopPercent: 0,
      shares: 0,
      positionValue: 0,
      allocationPercent: 0,
      actualRiskDollars: 0,
      cappedByAllocation: false,
      rrRatio: 0,
      adrMultiplier: null,
      adrStatus: 'none',
      reason: 'invalid_inputs'
    };
  }

  // 2. Division by zero / indistinguishable price check
  const riskPerShare = Math.abs(entryPrice - stopPrice);
  if (riskPerShare < 1e-6) {
    return {
      valid: false,
      side: 'LONG',
      riskPerShare: 0,
      stopPercent: 0,
      shares: 0,
      positionValue: 0,
      allocationPercent: 0,
      actualRiskDollars: 0,
      cappedByAllocation: false,
      rrRatio: 0,
      adrMultiplier: null,
      adrStatus: 'none',
      reason: 'entry_equals_stop'
    };
  }

  const side: 'LONG' | 'SHORT' = entryPrice > stopPrice ? 'LONG' : 'SHORT';

  // 3. Trade direction & target alignment validation
  if (side === 'LONG' && targetPrice <= entryPrice) {
    return {
      valid: false,
      side,
      riskPerShare,
      stopPercent: (riskPerShare / entryPrice) * 100,
      shares: 0,
      positionValue: 0,
      allocationPercent: 0,
      actualRiskDollars: 0,
      cappedByAllocation: false,
      rrRatio: 0,
      adrMultiplier: null,
      adrStatus: 'none',
      reason: 'target_below_or_equal_entry'
    };
  }
  if (side === 'SHORT' && targetPrice >= entryPrice) {
    return {
      valid: false,
      side,
      riskPerShare,
      stopPercent: (riskPerShare / entryPrice) * 100,
      shares: 0,
      positionValue: 0,
      allocationPercent: 0,
      actualRiskDollars: 0,
      cappedByAllocation: false,
      rrRatio: 0,
      adrMultiplier: null,
      adrStatus: 'none',
      reason: 'target_above_or_equal_entry'
    };
  }

  // 4. Position sizing math
  const maxRiskDollars = accountSize * (riskPercent / 100);
  const maxPositionDollars = accountSize * (maxAllocationPercent / 100);

  const rawRiskShares = Math.floor(maxRiskDollars / riskPerShare);
  const maxAllocShares = Math.floor(maxPositionDollars / entryPrice);
  const shares = Math.max(0, Math.min(rawRiskShares, maxAllocShares));
  const cappedByAllocation = rawRiskShares > maxAllocShares;

  const positionValue = shares * entryPrice;
  const allocationPercent = (positionValue / accountSize) * 100;
  const actualRiskDollars = shares * riskPerShare;
  const stopPercent = (riskPerShare / entryPrice) * 100;

  const rewardPerShare = side === 'LONG' ? (targetPrice - entryPrice) : (entryPrice - targetPrice);
  const rrRatio = rewardPerShare / riskPerShare;

  const safeAdr = Number.isFinite(adr20Percent) && adr20Percent > 0 ? adr20Percent : null;
  const adrMultiplier = safeAdr ? stopPercent / safeAdr : null;
  let adrStatus: 'tight' | 'ok' | 'wide' | 'none' = 'none';
  if (adrMultiplier !== null) {
    if (adrMultiplier < 0.5) adrStatus = 'tight';
    else if (adrMultiplier > 1.5) adrStatus = 'wide';
    else adrStatus = 'ok';
  }

  // 5. Zero-shares check (insufficient capital or fractional share not supported)
  if (shares <= 0) {
    return {
      valid: false,
      side,
      riskPerShare,
      stopPercent,
      shares: 0,
      positionValue: 0,
      allocationPercent: 0,
      actualRiskDollars: 0,
      cappedByAllocation,
      rrRatio,
      adrMultiplier,
      adrStatus,
      reason: 'zero_shares_insufficient_budget'
    };
  }

  return {
    valid: true,
    side,
    riskPerShare,
    stopPercent,
    shares,
    positionValue,
    allocationPercent,
    actualRiskDollars,
    cappedByAllocation,
    rrRatio,
    adrMultiplier,
    adrStatus
  };
}
