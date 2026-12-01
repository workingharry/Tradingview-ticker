import type { ActiveRiskSnapshot } from '../chart/DrawingSyncEngine';
import {
  formatOrderTicket,
  sanitizeRiskSettings,
  type RiskProfileSettings
} from '../chart/positionSizer';

export interface RiskHudPanelOptions {
  container: HTMLElement;
  initialSettings: RiskProfileSettings;
  onSettingsChange: (settings: RiskProfileSettings) => void;
  onAttachRR: () => void;
  onVisibilityChange?: (visible: boolean) => void;
}

export class RiskHudPanel {
  private root: HTMLDivElement;
  private symbol = 'NVDA';
  private adr20Percent: number | null = null;
  private settings: RiskProfileSettings;
  private snapshot: ActiveRiskSnapshot | null = null;
  private isOpenState = true;
  private copyResetTimer: ReturnType<typeof setTimeout> | null = null;

  private adrBadgeEl!: HTMLSpanElement;
  private accountInput!: HTMLInputElement;
  private riskInput!: HTMLInputElement;
  private maxAllocInput!: HTMLInputElement;
  private emptyStateEl!: HTMLDivElement;
  private ticketBodyEl!: HTMLDivElement;
  private sidePillEl!: HTMLSpanElement;
  private symLabelEl!: HTMLSpanElement;
  private rrBadgeEl!: HTMLSpanElement;
  private sharesValEl!: HTMLSpanElement;
  private posValEl!: HTMLSpanElement;
  private riskValEl!: HTMLSpanElement;
  private stopValEl!: HTMLSpanElement;
  private adrStopValEl!: HTMLSpanElement;
  private copyBtnEl!: HTMLButtonElement;

  private onSettingsChange: (settings: RiskProfileSettings) => void;
  private onAttachRR: () => void;
  private onVisibilityChange?: (visible: boolean) => void;

  constructor(options: RiskHudPanelOptions) {
    this.settings = sanitizeRiskSettings(options.initialSettings);
    this.onSettingsChange = options.onSettingsChange;
    this.onAttachRR = options.onAttachRR;
    this.onVisibilityChange = options.onVisibilityChange;

    this.root = document.createElement('div');
    this.root.className = 'risk-hud-panel';
    this.root.setAttribute('aria-label', 'Position Sizer and Order Ticket');
    this.buildDom();
    options.container.appendChild(this.root);
    this.render();
  }

  public isOpen(): boolean {
    return this.isOpenState;
  }

  public toggle(force?: boolean): boolean {
    this.isOpenState = typeof force === 'boolean' ? force : !this.isOpenState;
    this.root.classList.toggle('collapsed', !this.isOpenState);
    this.onVisibilityChange?.(this.isOpenState);
    return this.isOpenState;
  }

  public setSymbolContext(symbol: string, adr20Percent: number | null): void {
    this.symbol = symbol.trim().toUpperCase() || 'SYMBOL';
    this.adr20Percent = adr20Percent;
    this.render();
  }

  public setSnapshot(snapshot: ActiveRiskSnapshot | null): void {
    this.snapshot = snapshot;
    this.render();
  }

  public destroy(): void {
    if (this.copyResetTimer) {
      clearTimeout(this.copyResetTimer);
      this.copyResetTimer = null;
    }
    if (this.root.parentNode) {
      this.root.parentNode.removeChild(this.root);
    }
  }

  private buildDom(): void {
    this.root.innerHTML = `
      <div class="risk-hud-header">
        <div class="risk-hud-title-row">
          <span class="risk-hud-title">Position Sizer</span>
          <span class="risk-hud-adr-badge" data-role="adr-badge">ADR20 —</span>
        </div>
        <button type="button" class="risk-hud-close" data-role="close-btn" title="Hide Sizer Panel">×</button>
      </div>
      <div class="risk-hud-inputs">
        <label class="risk-field">
          <span>Account ($)</span>
          <input type="number" min="100" step="1000" data-role="account" />
        </label>
        <label class="risk-field">
          <span>Risk (%)</span>
          <input type="number" min="0.05" max="100" step="0.25" data-role="risk" />
        </label>
        <label class="risk-field">
          <span>Max Alloc (%)</span>
          <input type="number" min="1" max="100" step="5" data-role="max-alloc" />
        </label>
      </div>
      <div class="risk-hud-empty" data-role="empty-state">
        <span class="risk-hud-empty-text">No active R:R box on chart</span>
        <button type="button" class="action-btn risk-hud-drop-btn" data-role="drop-rr">Drop R:R Box (Shift+R)</button>
      </div>
      <div class="risk-hud-ticket hidden" data-role="ticket-body">
        <div class="risk-ticket-top">
          <div class="risk-ticket-id">
            <span class="risk-side-pill" data-role="side-pill">LONG</span>
            <span class="risk-ticket-symbol" data-role="sym-label">NVDA</span>
          </div>
          <span class="risk-rr-badge" data-role="rr-badge">R:R 3.00</span>
        </div>
        <div class="risk-ticket-grid">
          <div class="risk-stat">
            <span class="risk-stat-label">Shares</span>
            <span class="risk-stat-val highlight" data-role="shares-val">—</span>
          </div>
          <div class="risk-stat">
            <span class="risk-stat-label">Position</span>
            <span class="risk-stat-val" data-role="pos-val">—</span>
          </div>
          <div class="risk-stat">
            <span class="risk-stat-label">Actual Risk</span>
            <span class="risk-stat-val" data-role="risk-val">—</span>
          </div>
          <div class="risk-stat">
            <span class="risk-stat-label">Stop Dist</span>
            <span class="risk-stat-val" data-role="stop-val">—</span>
          </div>
        </div>
        <div class="risk-ticket-footer">
          <span class="risk-adr-status" data-role="adr-stop-val">ADR —</span>
          <button type="button" class="action-btn risk-copy-btn" data-role="copy-btn">Copy Ticket</button>
        </div>
      </div>
    `;

    const q = <T extends HTMLElement>(role: string): T =>
      this.root.querySelector(`[data-role="${role}"]`) as T;

    this.adrBadgeEl = q<HTMLSpanElement>('adr-badge');
    this.accountInput = q<HTMLInputElement>('account');
    this.riskInput = q<HTMLInputElement>('risk');
    this.maxAllocInput = q<HTMLInputElement>('max-alloc');
    this.emptyStateEl = q<HTMLDivElement>('empty-state');
    this.ticketBodyEl = q<HTMLDivElement>('ticket-body');
    this.sidePillEl = q<HTMLSpanElement>('side-pill');
    this.symLabelEl = q<HTMLSpanElement>('sym-label');
    this.rrBadgeEl = q<HTMLSpanElement>('rr-badge');
    this.sharesValEl = q<HTMLSpanElement>('shares-val');
    this.posValEl = q<HTMLSpanElement>('pos-val');
    this.riskValEl = q<HTMLSpanElement>('risk-val');
    this.stopValEl = q<HTMLSpanElement>('stop-val');
    this.adrStopValEl = q<HTMLSpanElement>('adr-stop-val');
    this.copyBtnEl = q<HTMLButtonElement>('copy-btn');

    this.accountInput.value = String(this.settings.accountSize);
    this.riskInput.value = String(this.settings.riskPercent);
    this.maxAllocInput.value = String(this.settings.maxAllocationPercent);

    const handleInput = () => {
      const next = sanitizeRiskSettings(
        {
          accountSize: Number(this.accountInput.value),
          riskPercent: Number(this.riskInput.value),
          maxAllocationPercent: Number(this.maxAllocInput.value)
        },
        this.settings
      );
      this.settings = next;
      this.onSettingsChange(next);
    };

    this.accountInput.addEventListener('change', handleInput);
    this.riskInput.addEventListener('change', handleInput);
    this.maxAllocInput.addEventListener('change', handleInput);
    this.accountInput.addEventListener('input', handleInput);
    this.riskInput.addEventListener('input', handleInput);
    this.maxAllocInput.addEventListener('input', handleInput);

    q<HTMLButtonElement>('close-btn').addEventListener('click', () => {
      this.toggle(false);
    });
    q<HTMLButtonElement>('drop-rr').addEventListener('click', () => {
      this.onAttachRR();
    });
    this.copyBtnEl.addEventListener('click', () => {
      void this.copyCurrentTicket();
    });
  }

  private async copyCurrentTicket(): Promise<void> {
    if (!this.snapshot) return;
    const text = formatOrderTicket(this.symbol, this.snapshot.state, this.snapshot.metrics);
    let copied = false;

    try {
      if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(text);
        copied = true;
      }
    } catch {
      copied = false;
    }

    if (!copied && typeof document !== 'undefined') {
      try {
        const ta = document.createElement('textarea');
        ta.value = text;
        ta.style.position = 'fixed';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.select();
        copied = document.execCommand('copy');
        document.body.removeChild(ta);
      } catch {
        copied = false;
      }
    }

    if (copied) {
      this.copyBtnEl.textContent = 'Copied ✓';
      if (this.copyResetTimer) clearTimeout(this.copyResetTimer);
      this.copyResetTimer = setTimeout(() => {
        this.copyBtnEl.textContent = 'Copy Ticket';
      }, 1500);
    }
  }

  private render(): void {
    this.adrBadgeEl.textContent =
      this.adr20Percent !== null ? `ADR20 ${this.adr20Percent.toFixed(2)}%` : 'ADR20 —';

    if (!this.snapshot) {
      this.emptyStateEl.classList.remove('hidden');
      this.ticketBodyEl.classList.add('hidden');
      return;
    }

    this.emptyStateEl.classList.add('hidden');
    this.ticketBodyEl.classList.remove('hidden');

    const { state, metrics } = this.snapshot;
    this.symLabelEl.textContent = this.symbol;
    this.sidePillEl.textContent = metrics.side;
    this.sidePillEl.className = `risk-side-pill ${metrics.side === 'SHORT' ? 'short' : 'long'}`;

    if (!metrics.valid) {
      this.rrBadgeEl.textContent = 'Invalid';
      this.sharesValEl.textContent = '0 sh';
      this.posValEl.textContent = '—';
      this.riskValEl.textContent = '—';
      this.stopValEl.textContent = `${metrics.stopPercent.toFixed(2)}%`;
      this.adrStopValEl.textContent = metrics.reason || 'Check prices';
      this.adrStopValEl.className = 'risk-adr-status wide';
      this.copyBtnEl.disabled = true;
      return;
    }

    this.copyBtnEl.disabled = false;
    this.rrBadgeEl.textContent = `R:R ${metrics.rrRatio.toFixed(2)}`;
    this.sharesValEl.textContent = `${metrics.shares} sh${metrics.cappedByAllocation ? ' [CAP]' : ''}`;
    this.posValEl.textContent = `$${Math.round(metrics.positionValue).toLocaleString('en-US')} (${metrics.allocationPercent.toFixed(1)}%)`;
    this.riskValEl.textContent = `$${metrics.actualRiskDollars.toFixed(0)} (${state.riskPercent.toFixed(2)}%)`;
    this.stopValEl.textContent = `$${state.stopPrice.toFixed(2)} (-${metrics.stopPercent.toFixed(2)}%)`;

    if (metrics.adrMultiplier === null) {
      this.adrStopValEl.textContent = 'ADR N/A';
      this.adrStopValEl.className = 'risk-adr-status';
    } else {
      const statusLabel =
        metrics.adrStatus === 'tight' ? 'Tight' : metrics.adrStatus === 'wide' ? 'Wide' : 'Optimal';
      this.adrStopValEl.textContent = `${metrics.adrMultiplier.toFixed(2)}× ADR (${statusLabel})`;
      this.adrStopValEl.className = `risk-adr-status ${metrics.adrStatus}`;
    }
  }
}
