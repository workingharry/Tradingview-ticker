import { describe, it, expect, vi, beforeEach } from 'vitest';
import { RiskHudPanel } from './RiskHudPanel';
import { calculatePositionMetrics } from '../chart/positionSizer';

function createMockDom() {
  const roleMap = new Map<string, any>();

  const makeEl = (tag: string) => {
    const classSet = new Set<string>();
    const attrs: Record<string, string> = {};
    const listeners: Record<string, ((e?: any) => void)[]> = {};
    const children: any[] = [];

    const el: any = {
      tagName: tag.toUpperCase(),
      value: '',
      textContent: '',
      disabled: false,
      style: {},
      className: '',
      classList: {
        add: (c: string) => classSet.add(c),
        remove: (c: string) => classSet.delete(c),
        contains: (c: string) => classSet.has(c),
        toggle: (c: string, force?: boolean) => {
          if (force === true) classSet.add(c);
          else if (force === false) classSet.delete(c);
          else if (classSet.has(c)) classSet.delete(c);
          else classSet.add(c);
        }
      },
      setAttribute: (k: string, v: string) => {
        attrs[k] = v;
      },
      getAttribute: (k: string) => attrs[k] ?? null,
      appendChild: (child: any) => {
        child.parentNode = el;
        children.push(child);
      },
      removeChild: (child: any) => {
        const idx = children.indexOf(child);
        if (idx !== -1) children.splice(idx, 1);
      },
      addEventListener: (ev: string, fn: (e?: any) => void) => {
        if (!listeners[ev]) listeners[ev] = [];
        listeners[ev].push(fn);
      },
      dispatchEvent: (ev: { type: string }) => {
        (listeners[ev.type] || []).forEach((fn) => fn(ev));
      },
      querySelector: (sel: string) => {
        const m = sel.match(/\[data-role="([^"]+)"\]/);
        if (!m) return null;
        const role = m[1];
        if (!roleMap.has(role)) {
          const isInput = role === 'account' || role === 'risk' || role === 'max-alloc';
          const isBtn = role === 'close-btn' || role === 'drop-rr' || role === 'copy-btn';
          roleMap.set(role, makeEl(isInput ? 'input' : isBtn ? 'button' : 'div'));
        }
        return roleMap.get(role);
      }
    };
    return el;
  };

  (globalThis as any).document = {
    createElement: (tag: string) => makeEl(tag),
    body: makeEl('body'),
    execCommand: vi.fn(() => true)
  };

  return { makeEl, roleMap };
}

describe('RiskHudPanel', () => {
  let container: any;
  let roleMap: Map<string, any>;

  beforeEach(() => {
    const dom = createMockDom();
    container = dom.makeEl('div');
    roleMap = dom.roleMap;
  });

  it('renders initial settings, ADR20 context, and live order ticket metrics', () => {
    const onSettingsChange = vi.fn();
    const onAttachRR = vi.fn();
    const panel = new RiskHudPanel({
      container,
      initialSettings: { accountSize: 50000, riskPercent: 0.5, maxAllocationPercent: 20 },
      onSettingsChange,
      onAttachRR
    });

    expect(roleMap.get('account').value).toBe('50000');
    expect(roleMap.get('risk').value).toBe('0.5');
    expect(roleMap.get('max-alloc').value).toBe('20');
    expect(roleMap.get('empty-state').classList.contains('hidden')).toBe(false);

    panel.setSymbolContext('NVDA', 4.25);
    expect(roleMap.get('adr-badge').textContent).toBe('ADR20 4.25%');

    const state = {
      id: 'rr_1',
      startTime: 100 as any,
      endTime: 200 as any,
      entryPrice: 100,
      stopPrice: 95,
      targetPrice: 115,
      accountSize: 50000,
      riskPercent: 0.5,
      maxAllocationPercent: 20,
      adr20Percent: 4.25
    };
    panel.setSnapshot({ state, metrics: calculatePositionMetrics(state) });

    expect(roleMap.get('empty-state').classList.contains('hidden')).toBe(true);
    expect(roleMap.get('ticket-body').classList.contains('hidden')).toBe(false);
    expect(roleMap.get('shares-val').textContent).toBe('50 sh');
    expect(roleMap.get('rr-badge').textContent).toBe('R:R 3.00');
  });

  it('emits sanitized settings on user input and toggles visibility cleanly', () => {
    const onSettingsChange = vi.fn();
    const onVisibilityChange = vi.fn();
    const panel = new RiskHudPanel({
      container,
      initialSettings: { accountSize: 100000, riskPercent: 1.0, maxAllocationPercent: 25 },
      onSettingsChange,
      onAttachRR: vi.fn(),
      onVisibilityChange
    });

    roleMap.get('account').value = '75000';
    roleMap.get('risk').value = '1.5';
    roleMap.get('account').dispatchEvent({ type: 'change' });

    expect(onSettingsChange).toHaveBeenCalledWith({
      accountSize: 75000,
      riskPercent: 1.5,
      maxAllocationPercent: 25
    });

    expect(panel.toggle(false)).toBe(false);
    expect(onVisibilityChange).toHaveBeenCalledWith(false);
    expect(panel.toggle(true)).toBe(true);
    expect(onVisibilityChange).toHaveBeenCalledWith(true);
  });
});
