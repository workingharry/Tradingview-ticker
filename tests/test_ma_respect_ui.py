"""Stage 2 UI & security regression tests for EMA/SMA Support/Resistance Scanner."""

from __future__ import annotations

import json
import os
import re
import subprocess
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
INDEX_HTML_PATH = PROJECT_ROOT / "static" / "index.html"
APP_JS_PATH = PROJECT_ROOT / "static" / "app.js"
INDICATORS_JS_PATH = PROJECT_ROOT / "static" / "indicators.js"
STYLE_CSS_PATH = PROJECT_ROOT / "static" / "style.css"

XSS_PAYLOAD = "<img src=x onerror=alert(1)>"


def _extract_js_function_block(js_text: str, fn_name: str) -> str:
    marker = f"function {fn_name}("
    start = js_text.find(marker)
    if start == -1:
        raise AssertionError(f"Function {fn_name} not found in static/app.js")
    brace_open = js_text.find("{", start)
    if brace_open == -1:
        raise AssertionError(f"Opening brace not found for {fn_name}")
    depth = 0
    for idx in range(brace_open, len(js_text)):
        ch = js_text[idx]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return js_text[start : idx + 1]
    raise AssertionError(f"Closing brace not found for {fn_name}")


def _run_node_ma_probe(scenario_js: str) -> dict:
    """Runs static/indicators.js + static/app.js in a hermetic Node VM DOM trap."""
    harness = (
        """
    const fs = require("fs");
    const vm = require("vm");
    const indicatorsCode = fs.readFileSync(INDICATORS_JS_PATH_PLACEHOLDER, "utf8");
    const appCode = fs.readFileSync(APP_JS_PATH_PLACEHOLDER, "utf8");

    const nonEmptyInnerHtmlWrites = [];
    let alertCalls = 0;

    function makeTrapEl(id) {
      const el = {
        id: id || "",
        tagName: "DIV",
        className: "",
        value: "",
        checked: false,
        disabled: false,
        title: "",
        _textContent: "",
        _innerHTML: "",
        style: { display: "", setProperty: function() {}, cssText: "" },
        attributes: {},
        children: [],
        dataset: {},
        classList: {
          _set: new Set(),
          add: function() { for (const a of arguments) this._set.add(a); },
          remove: function() { for (const a of arguments) this._set.delete(a); },
          toggle: function(c, force) {
            if (force === true) this._set.add(c);
            else if (force === false) this._set.delete(c);
            else if (this._set.has(c)) this._set.delete(c);
            else this._set.add(c);
          },
          contains: function(c) { return this._set.has(c); }
        },
        setAttribute: function(k, v) { this.attributes[k] = String(v); },
        getAttribute: function(k) { return this.attributes[k] || null; },
        appendChild: function(child) { this.children.push(child); return child; },
        removeChild: function(child) {
          const i = this.children.indexOf(child);
          if (i !== -1) this.children.splice(i, 1);
          return child;
        },
        querySelector: function() { return null; },
        querySelectorAll: function(sel) {
          if (sel === ".ma-respect-row") {
            return this.children.filter(c => String(c.className || "").includes("ma-respect-row"));
          }
          return [];
        },
        addEventListener: function() {},
        focus: function() {},
        get firstChild() {
          return this.children.length > 0 ? this.children[0] : null;
        },
        get textContent() { return this._textContent; },
        set textContent(v) {
          this._textContent = v == null ? "" : String(v);
          if (this._textContent === "") this.children = [];
        },
        get innerHTML() { return this._innerHTML; },
        set innerHTML(v) {
          const s = String(v);
          if (s.trim() !== "") {
            nonEmptyInnerHtmlWrites.push({ id: this.id || this.tagName, value: s });
          }
          this._innerHTML = s;
          if (s === "") this.children = [];
        },
      };
      return el;
    }

    const domMap = {};
    function getEl(id) {
      if (!domMap[id]) domMap[id] = makeTrapEl(id);
      return domMap[id];
    }

    // Initialize default hidden panel state matching static/index.html
    getEl("maRespectPanel").style.display = "none";

    const createdPriceLines = [];
    const removedPriceLines = [];
    let priceLineSeq = 0;

    const mockCandleSeries = {
      createPriceLine: function(opts) {
        const handle = { _id: ++priceLineSeq, opts: Object.assign({}, opts) };
        createdPriceLines.push(handle);
        return handle;
      },
      removePriceLine: function(handle) {
        removedPriceLines.push(handle);
      }
    };

    const documentObj = {
      body: makeTrapEl("body"),
      getElementById: function(id) { return getEl(id); },
      createElement: function(tag) {
        const el = makeTrapEl("");
        el.tagName = String(tag).toUpperCase();
        return el;
      },
      querySelector: function() { return null; },
      querySelectorAll: function() { return []; },
      addEventListener: function() {},
      removeEventListener: function() {},
      documentElement: makeTrapEl("html"),
    };

    const sandbox = {
      console,
      Math,
      Date,
      Number,
      String,
      Boolean,
      Array,
      Object,
      JSON,
      RegExp,
      Error,
      Intl,
      isFinite,
      isNaN,
      parseFloat,
      parseInt,
      encodeURIComponent,
      decodeURIComponent,
      setTimeout: () => 0,
      clearTimeout: () => {},
      setInterval: () => 1,
      clearInterval: () => {},
      document: documentObj,
      navigator: {},
      location: { host: "127.0.0.1:8000", origin: "http://127.0.0.1:8000", protocol: "http:", search: "" },
      innerWidth: 1440,
      innerHeight: 900,
      addEventListener: function() {},
      removeEventListener: function() {},
      matchMedia: function() { return { matches: false, addEventListener: function() {} }; },
      AbortController: function() { this.signal = {}; this.abort = function() {}; },
      localStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
      sessionStorage: { getItem: () => null, setItem: () => {}, removeItem: () => {} },
      fetch: () => Promise.resolve({ ok: true, json: () => Promise.resolve({}) }),
      LightweightCharts: {
        LineStyle: { Solid: 0, Dotted: 1, Dashed: 2, LargeDashed: 3, SparseDotted: 4 }
      },
      alert: () => { alertCalls += 1; },
      WebSocket: function() { return { close: () => {}, send: () => {} }; },
      IntersectionObserver: function() { return { observe: () => {}, disconnect: () => {} }; },
      ResizeObserver: function() { return { observe: () => {}, disconnect: () => {} }; },
      CustomEvent: function(n, d) { return { type: n, detail: d }; },
      requestAnimationFrame: () => 0,
      __createdPriceLines: createdPriceLines,
      __removedPriceLines: removedPriceLines,
      __mockCandleSeries: mockCandleSeries,
      __getEl: getEl,
    };
    sandbox.window = sandbox;
    sandbox.globalThis = sandbox;
    sandbox.self = sandbox;

    const ctx = vm.createContext(sandbox);
    vm.runInContext(indicatorsCode, ctx, { filename: "static/indicators.js" });
    vm.runInContext(appCode, ctx, { filename: "static/app.js" });
    const out = vm.runInContext("(async () => { " + SCENARIO_PLACEHOLDER + " })()", ctx);
    Promise.resolve(out).then((result) => {
      process.stdout.write(JSON.stringify({
        alertCalls,
        nonEmptyInnerHtmlWrites,
        result,
      }));
    }).catch((err) => {
      console.error(err && err.stack ? err.stack : String(err));
      process.exit(1);
    });
    """
        .replace("INDICATORS_JS_PATH_PLACEHOLDER", json.dumps(str(INDICATORS_JS_PATH)))
        .replace("APP_JS_PATH_PLACEHOLDER", json.dumps(str(APP_JS_PATH)))
        .replace("SCENARIO_PLACEHOLDER", json.dumps(scenario_js))
    )
    node_env = os.environ.copy()
    node_env["PATH"] = f"/opt/homebrew/bin:/usr/local/bin:{node_env.get('PATH', '')}"
    proc = subprocess.run(
        ["node", "-e", harness],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
        env=node_env,
    )
    if proc.returncode != 0:
        raise AssertionError(f"Node probe failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    return json.loads(proc.stdout)


class TestMaRespectUiHtmlAndCss(unittest.TestCase):
    def test_html_has_ma_respect_button_and_panel_hidden_by_default(self):
        html = INDEX_HTML_PATH.read_text(encoding="utf-8")
        for el_id in (
            'id="maRespectBtn"',
            'id="maRespectBtnLabel"',
            'id="maRespectPanel"',
            'id="closeMaRespectPanel"',
            'id="maRespectStatus"',
            'id="maRespectTableWrap"',
            'id="maRespectResults"',
            'id="maRespectFooter"',
        ):
            self.assertIn(el_id, html)

        panel_match = re.search(r'<div[^>]*id="maRespectPanel"[^>]*>', html)
        self.assertIsNotNone(panel_match)
        self.assertRegex(panel_match.group(0), r'style="[^"]*display:\s*none')

    def test_style_css_defines_dark_and_light_ma_respect_theme_rules(self):
        css = STYLE_CSS_PATH.read_text(encoding="utf-8")
        for selector in (
            ".ma-respect-panel",
            ".ma-respect-table",
            ".ma-respect-row",
            ".ma-respect-role-badge.role-support",
            ".ma-respect-role-badge.role-resistance",
            ':root[data-theme="light"] .ma-respect-panel',
        ):
            self.assertIn(selector, css)


class TestMaRespectUiStaticAndLifecycle(unittest.TestCase):
    def test_ma_respect_controllers_exist_and_use_zero_innerhtml(self):
        js = APP_JS_PATH.read_text(encoding="utf-8")
        for fn_name in (
            "clearMaRespectOverlayLine",
            "overlayMaRespectLine",
            "renderMaRespectResults",
            "runMaRespectScan",
            "closeMaRespectPanelHandler",
            "toggleMaRespectPanel",
        ):
            block = _extract_js_function_block(js, fn_name)
            self.assertNotIn(
                ".innerHTML",
                block,
                msg=f"{fn_name} must not write .innerHTML; use textContent/clearNodeChildrenSafe",
            )

        # Verify lifecycle hooks in existing functions
        render_block = _extract_js_function_block(js, "renderChartData")
        self.assertIn("runMaRespectScan()", render_block)

        switch_sym_block = _extract_js_function_block(js, "switchSymbol")
        self.assertIn("clearMaRespectOverlayLine()", switch_sym_block)

        switch_eng_block = _extract_js_function_block(js, "switchChartEngine")
        self.assertIn("clearMaRespectOverlayLine()", switch_eng_block)

        apply_range_block = _extract_js_function_block(js, "applyDateRange")
        self.assertIn("clearMaRespectOverlayLine()", apply_range_block)
        self.assertIn("runMaRespectScan()", apply_range_block)


class TestMaRespectUiNodeVmBehavior(unittest.TestCase):
    def test_render_ma_respect_results_is_xss_safe_and_renders_fields(self):
        scenario = f"""
        candleSeries = __mockCandleSeries;
        const payload = {json.dumps(XSS_PAYLOAD)};
        renderMaRespectResults([
          {{
            maType: payload,
            period: 14,
            trend: "above",
            score: 0.875,
            bounces: 4,
            touches: 5,
            regimeBars: 42,
            lastMaValue: 123.45
          }},
          {{
            maType: "SMA",
            period: 33,
            trend: "below",
            score: 0.75,
            bounces: 3,
            touches: 4,
            regimeBars: 28,
            lastMaValue: 130.0
          }}
        ]);
        const tbody = __getEl("maRespectResults");
        const wrap = __getEl("maRespectTableWrap");
        return {{
          tableWrapDisplay: wrap.style.display,
          rowCount: tbody.children.length,
          row0Cells: tbody.children[0].children.map(c => c.children.length ? c.children[0].textContent : c.textContent),
          row1Cells: tbody.children[1].children.map(c => c.children.length ? c.children[0].textContent : c.textContent),
        }};
        """
        out = _run_node_ma_probe(scenario)
        self.assertEqual(out["alertCalls"], 0)
        self.assertEqual(out["nonEmptyInnerHtmlWrites"], [])
        res = out["result"]
        self.assertEqual(res["tableWrapDisplay"], "block")
        self.assertEqual(res["rowCount"], 2)
        self.assertEqual(res["row0Cells"][0], "1")
        self.assertEqual(res["row0Cells"][1], f"{XSS_PAYLOAD}14")
        self.assertEqual(res["row0Cells"][2], "支撐")
        self.assertEqual(res["row0Cells"][3], "87.5%")
        self.assertEqual(res["row0Cells"][4], "4/5")
        self.assertEqual(res["row0Cells"][5], "42 根")
        self.assertEqual(res["row1Cells"][2], "壓力")

    def test_run_ma_respect_scan_enforces_timeframe_and_min_bars(self):
        scenario = """
        candleSeries = __mockCandleSeries;
        // First draw a stale line to ensure switching to 1h clears it
        overlayMaRespectLine({ maType: "EMA", period: 20, trend: "above", lastMaValue: 100 });
        activeTimeframe = "1h";
        currentRawBars = Array.from({ length: 40 }, (_, i) => ({
          time: i + 1, open: 100, high: 101, low: 99, close: 100
        }));
        const res1h = runMaRespectScan();
        const status1h = __getEl("maRespectStatus").textContent;
        const removedAfter1h = __removedPriceLines.length;

        activeTimeframe = "1D";
        currentRawBars = Array.from({ length: 10 }, (_, i) => ({
          time: i + 1, open: 100, high: 101, low: 99, close: 100
        }));
        const resShort = runMaRespectScan();
        const statusShort = __getEl("maRespectStatus").textContent;

        return {
          res1hCount: res1h.length,
          status1h,
          removedAfter1h,
          resShortCount: resShort.length,
          statusShort,
        };
        """
        out = _run_node_ma_probe(scenario)
        res = out["result"]
        self.assertEqual(res["res1hCount"], 0)
        self.assertIn("僅支援 1D / 1W", res["status1h"])
        self.assertEqual(res["removedAfter1h"], 1)
        self.assertEqual(res["resShortCount"], 0)
        self.assertIn("15 根", res["statusShort"])

    def test_toggle_scan_draws_dashed_overlay_and_cleans_up_on_replace_or_close(self):
        scenario = """
        candleSeries = __mockCandleSeries;
        activeTimeframe = "1D";
        activeSymbol = "TEST";

        // Build 70 bars with repeated bounces near a rising MA so calcMaSupportResistance returns hits
        const bars = [];
        for (let i = 0; i < 70; i++) {
          const base = 100 + i * 0.6;
          // Every 6th bar dips slightly to kiss the slower MA without decisively closing below it
          const isTouch = i >= 20 && i % 6 === 0;
          const low = isTouch ? base - 3.0 : base - 0.6;
          const close = isTouch ? base + 0.8 : base + 0.5;
          bars.push({
            time: 1700000000 + i * 86400,
            open: base,
            high: close + 0.7,
            low,
            close,
            volume: 100000
          });
        }
        currentRawBars = bars;

        toggleMaRespectPanel();
        const panelDisplayAfterOpen = __getEl("maRespectPanel").style.display;
        const btnHasActive = __getEl("maRespectBtn").classList.contains("active");
        const rowCount = __getEl("maRespectResults").children.length;
        const statusText = __getEl("maRespectStatus").textContent;
        const createdAfterOpen = __createdPriceLines.length;
        const firstLineOpts = __createdPriceLines[0] ? __createdPriceLines[0].opts : null;
        const removedAfterOpen = __removedPriceLines.length;

        // Replace with a second overlay candidate -> must remove prior handle first
        overlayMaRespectLine({ maType: "SMA", period: 20, trend: "below", lastMaValue: 150.25 });
        const createdAfterReplace = __createdPriceLines.length;
        const removedAfterReplace = __removedPriceLines.length;
        const secondLineOpts = __createdPriceLines[1] ? __createdPriceLines[1].opts : null;

        // Close panel -> removes active line & hides panel
        closeMaRespectPanelHandler();
        const removedAfterClose = __removedPriceLines.length;
        const panelDisplayAfterClose = __getEl("maRespectPanel").style.display;

        return {
          panelDisplayAfterOpen,
          btnHasActive,
          rowCount,
          statusText,
          createdAfterOpen,
          firstLineOpts,
          removedAfterOpen,
          createdAfterReplace,
          removedAfterReplace,
          secondLineOpts,
          removedAfterClose,
          panelDisplayAfterClose,
        };
        """
        out = _run_node_ma_probe(scenario)
        self.assertEqual(out["nonEmptyInnerHtmlWrites"], [])
        res = out["result"]
        self.assertEqual(res["panelDisplayAfterOpen"], "flex")
        self.assertTrue(res["btnHasActive"])
        self.assertGreaterEqual(res["rowCount"], 1)
        self.assertLessEqual(res["rowCount"], 5)
        self.assertIn("(1D)", res["statusText"])
        self.assertEqual(res["createdAfterOpen"], 1)
        self.assertEqual(res["removedAfterOpen"], 0)
        self.assertEqual(res["firstLineOpts"]["lineStyle"], 2)  # LightweightCharts.LineStyle.Dashed
        self.assertIn(res["firstLineOpts"]["color"], ("#26a69a", "#ef5350"))

        self.assertEqual(res["createdAfterReplace"], 2)
        self.assertEqual(res["removedAfterReplace"], 1)
        self.assertEqual(res["secondLineOpts"]["color"], "#ef5350")
        self.assertEqual(res["secondLineOpts"]["title"], "SMA20 Resistance")
        self.assertEqual(res["secondLineOpts"]["price"], 150.25)

        self.assertEqual(res["removedAfterClose"], 2)
        self.assertEqual(res["panelDisplayAfterClose"], "none")


if __name__ == "__main__":
    unittest.main()
