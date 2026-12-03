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
        querySelector: function(sel) {
          if (sel === ".leg-ma-label") {
            return this._legLabel || null;
          }
          return null;
        },
        querySelectorAll: function(sel) {
          if (sel === ".ma-respect-row") {
            return this.children.filter(c => String(c.className || "").includes("ma-respect-row"));
          }
          return [];
        },
        addEventListener: function() {},
        focus: function() {},
        getContext: function() {
          return {
            clearRect: function() {},
            save: function() {},
            restore: function() {},
            beginPath: function() {},
            closePath: function() {},
            moveTo: function() {},
            lineTo: function() {},
            stroke: function() {},
            fill: function() {},
            fillRect: function() {},
            strokeRect: function() {},
            setLineDash: function() {},
            fillText: function() {},
            measureText: function() { return { width: 0 }; }
          };
        },
        getBoundingClientRect: function() { return { top: 0, left: 0, width: 800, height: 400 }; },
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

    // Initialize legend label spans inside #legEma10..#legSma200
    ["legEma10", "legEma21", "legEma30", "legSma50", "legSma200"].forEach((legId) => {
      const leg = getEl(legId);
      const lbl = makeTrapEl("");
      lbl.className = "leg-ma-label";
      leg._legLabel = lbl;
      leg.appendChild(lbl);
    });

    const createdPriceLines = [];
    const removedPriceLines = [];
    let priceLineSeq = 0;

    const addedOverlaySeries = [];
    const removedOverlaySeries = [];
    let overlaySeriesSeq = 0;

    function makeMockLineSeries(opts) {
      const handle = {
        _id: ++overlaySeriesSeq,
        opts: Object.assign({}, opts || {}),
        _data: [],
        _updates: [],
        setData: function(d) { this._data = Array.isArray(d) ? d.slice() : []; },
        update: function(pt) { this._updates.push(pt); },
        applyOptions: function(o) { Object.assign(this.opts, o || {}); }
      };
      return handle;
    }

    const mockChart = {
      addLineSeries: function(opts) {
        const s = makeMockLineSeries(opts);
        addedOverlaySeries.push(s);
        return s;
      },
      removeSeries: function(s) {
        removedOverlaySeries.push(s);
      },
      timeScale: function() {
        return {
          getVisibleLogicalRange: function() { return null; },
          setVisibleLogicalRange: function() {},
          fitContent: function() {}
        };
      }
    };

    const mockCandleSeries = {
      setData: function() {},
      setMarkers: function() {},
      priceToCoordinate: function() { return 100; },
      createPriceLine: function(opts) {
        const handle = { _id: ++priceLineSeq, opts: Object.assign({}, opts) };
        createdPriceLines.push(handle);
        return handle;
      },
      removePriceLine: function(handle) {
        removedPriceLines.push(handle);
      }
    };

    const storageData = {};
    const mockLocalStorage = {
      _data: storageData,
      getItem: function(k) { return Object.prototype.hasOwnProperty.call(storageData, k) ? storageData[k] : null; },
      setItem: function(k, v) { storageData[k] = String(v); },
      removeItem: function(k) { delete storageData[k]; }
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
      localStorage: mockLocalStorage,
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
      __addedOverlaySeries: addedOverlaySeries,
      __removedOverlaySeries: removedOverlaySeries,
      __makeMockLineSeries: makeMockLineSeries,
      __mockChart: mockChart,
      __mockCandleSeries: mockCandleSeries,
      __storageData: storageData,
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

    def test_html_has_custom_ma_period_inputs_with_defaults_and_insert_column(self):
        html = INDEX_HTML_PATH.read_text(encoding="utf-8")
        expected_inputs = (
            ("numEma10Period", "10"),
            ("numEma21Period", "21"),
            ("numEma30Period", "30"),
            ("numSma50Period", "50"),
            ("numSma200Period", "200"),
        )
        for input_id, default_val in expected_inputs:
            match = re.search(rf'<input[^>]*id="{input_id}"[^>]*>', html)
            self.assertIsNotNone(match, msg=f"Missing #{input_id} in static/index.html")
            tag = match.group(0)
            self.assertIn('class="ma-period-input"', tag)
            self.assertIn('min="2"', tag)
            self.assertIn('max="400"', tag)
            self.assertIn(f'value="{default_val}"', tag)

        self.assertIn("<th>操作</th>", html)

    def test_style_css_defines_dark_and_light_ma_respect_theme_rules(self):
        css = STYLE_CSS_PATH.read_text(encoding="utf-8")
        for selector in (
            ".ma-respect-panel",
            ".ma-respect-table",
            ".ma-respect-row",
            ".ma-respect-role-badge.role-support",
            ".ma-respect-role-badge.role-resistance",
            ':root[data-theme="light"] .ma-respect-panel',
            ".ma-period-input",
            ':root[data-theme="light"] .ma-period-input',
            ".ma-respect-insert-btn",
            ':root[data-theme="light"] .ma-respect-insert-btn',
        ):
            self.assertIn(selector, css)


class TestMaRespectUiStaticAndLifecycle(unittest.TestCase):
    def test_ma_respect_controllers_exist_and_use_zero_innerhtml(self):
        js = APP_JS_PATH.read_text(encoding="utf-8")
        for fn_name in (
            "clearMaRespectOverlayLine",
            "overlayMaRespectLine",
            "clearMaRespectOverlaySeries",
            "insertMaRespectOverlaySeries",
            "renderMaRespectResults",
            "runMaRespectScan",
            "closeMaRespectPanelHandler",
            "toggleMaRespectPanel",
            "syncMaPeriodDisplayLabels",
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
        self.assertIn("clearMaRespectOverlaySeries()", switch_sym_block)

        switch_eng_block = _extract_js_function_block(js, "switchChartEngine")
        self.assertIn("clearMaRespectOverlayLine()", switch_eng_block)
        self.assertIn("clearMaRespectOverlaySeries()", switch_eng_block)

        apply_range_block = _extract_js_function_block(js, "applyDateRange")
        self.assertIn("clearMaRespectOverlayLine()", apply_range_block)
        self.assertIn("clearMaRespectOverlaySeries()", apply_range_block)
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

    def test_node_vm_load_saved_indicator_config_backward_compatibility(self):
        scenario = """
        // Simulate legacy localStorage payload without new *Period keys
        __storageData["tv_indicator_config"] = JSON.stringify({ ema10: false, sma200: true });
        const mergedLegacy = loadSavedIndicatorConfig();

        // Simulate out-of-range and invalid saved periods
        __storageData["tv_indicator_config"] = JSON.stringify({
          ema10Period: 1,
          ema21Period: 15,
          ema30Period: 999,
          sma50Period: "not-a-number",
          sma200Period: 250
        });
        const mergedClamped = loadSavedIndicatorConfig();

        return { mergedLegacy, mergedClamped };
        """
        out = _run_node_ma_probe(scenario)
        res = out["result"]
        legacy = res["mergedLegacy"]
        self.assertFalse(legacy["ema10"])
        self.assertTrue(legacy["sma200"])
        self.assertEqual(legacy["ema10Period"], 10)
        self.assertEqual(legacy["ema21Period"], 21)
        self.assertEqual(legacy["ema30Period"], 30)
        self.assertEqual(legacy["sma50Period"], 50)
        self.assertEqual(legacy["sma200Period"], 200)

        clamped = res["mergedClamped"]
        self.assertEqual(clamped["ema10Period"], 2)
        self.assertEqual(clamped["ema21Period"], 15)
        self.assertEqual(clamped["ema30Period"], 400)
        self.assertEqual(clamped["sma50Period"], 50)
        self.assertEqual(clamped["sma200Period"], 250)

    def test_node_vm_period_input_onchange_clamps_and_calls_calc_with_new_periods(self):
        scenario = """
        chart = __mockChart;
        candleSeries = __mockCandleSeries;
        volumeSeries = __makeMockLineSeries();
        ema10Series = __makeMockLineSeries({ title: "EMA 10" });
        ema21Series = __makeMockLineSeries({ title: "EMA 21" });
        ema30Series = __makeMockLineSeries({ title: "EMA 30" });
        sma50Series = __makeMockLineSeries({ title: "SMA 50" });
        sma200Series = __makeMockLineSeries({ title: "SMA 200" });
        volSmaSeries = __makeMockLineSeries();
        bbUpperSeries = __makeMockLineSeries();
        bbLowerSeries = __makeMockLineSeries();

        currentRawBars = Array.from({ length: 240 }, (_, i) => ({
          time: 1700000000 + i * 86400,
          open: 100 + i * 0.2,
          high: 102 + i * 0.2,
          low: 99 + i * 0.2,
          close: 101 + i * 0.2,
          volume: 100000
        }));

        const emaCalls = [];
        const smaCalls = [];
        const origCalcEMA = window.Indicators.calcEMA;
        const origCalcSMA = window.Indicators.calcSMA;
        window.Indicators.calcEMA = function(bars, period) {
          emaCalls.push(period);
          return origCalcEMA(bars, period);
        };
        window.Indicators.calcSMA = function(bars, period) {
          smaCalls.push(period);
          return origCalcSMA(bars, period);
        };

        initEventListeners();

        const inp10 = __getEl("numEma10Period");
        inp10.value = "14";
        inp10.onchange({ target: inp10 });

        emaCalls.length = 0;
        smaCalls.length = 0;
        const inp200 = __getEl("numSma200Period");
        inp200.value = "999"; // out of range -> clamp to 400
        inp200.onchange({ target: inp200 });

        const saved = JSON.parse(__storageData["tv_indicator_config"] || "{}");
        return {
          ema10Period: indicatorConfig.ema10Period,
          sma200Period: indicatorConfig.sma200Period,
          inp200ClampedValue: inp200.value,
          savedEma10Period: saved.ema10Period,
          savedSma200Period: saved.sma200Period,
          emaCallsAfterSecondEdit: emaCalls.slice(),
          smaCallsAfterSecondEdit: smaCalls.slice(),
          ema10Title: ema10Series.opts.title,
          sma200Title: sma200Series.opts.title,
          legEma10Text: __getEl("legEma10").querySelector(".leg-ma-label").textContent,
          legSma200Text: __getEl("legSma200").querySelector(".leg-ma-label").textContent,
        };
        """
        out = _run_node_ma_probe(scenario)
        self.assertEqual(out["nonEmptyInnerHtmlWrites"], [])
        res = out["result"]
        self.assertEqual(res["ema10Period"], 14)
        self.assertEqual(res["sma200Period"], 400)
        self.assertEqual(res["inp200ClampedValue"], "400")
        self.assertEqual(res["savedEma10Period"], 14)
        self.assertEqual(res["savedSma200Period"], 400)
        self.assertIn(14, res["emaCallsAfterSecondEdit"])
        self.assertNotIn(10, res["emaCallsAfterSecondEdit"])
        self.assertIn(400, res["smaCallsAfterSecondEdit"])
        self.assertNotIn(200, res["smaCallsAfterSecondEdit"])
        self.assertEqual(res["ema10Title"], "EMA 14")
        self.assertEqual(res["sma200Title"], "SMA 400")
        self.assertEqual(res["legEma10Text"], "EMA14")
        self.assertEqual(res["legSma200Text"], "SMA400")

    def test_node_vm_insert_ma_respect_overlay_series_and_lifecycle_cleanup(self):
        scenario = """
        chart = __mockChart;
        candleSeries = __mockCandleSeries;
        ema10Series = __makeMockLineSeries({ title: "EMA 10" });
        const origEma10Ref = ema10Series;

        activeTimeframe = "1D";
        activeSymbol = "NVDA";
        currentRawBars = Array.from({ length: 60 }, (_, i) => ({
          time: 1700000000 + i * 86400,
          open: 100 + i * 0.5,
          high: 101 + i * 0.5,
          low: 99 + i * 0.5,
          close: 100.5 + i * 0.5,
          volume: 100000
        }));

        const cand1 = { maType: "EMA", period: 14, trend: "above", score: 0.9, bounces: 4, touches: 4, regimeBars: 30, lastMaValue: 120 };
        const cand2 = { maType: "SMA", period: 33, trend: "below", score: 0.8, bounces: 3, touches: 4, regimeBars: 22, lastMaValue: 125 };

        renderMaRespectResults([cand1, cand2]);
        const row0 = __getEl("maRespectResults").children[0];
        const insertBtn = row0.children[6].children[0];
        const insertBtnText = insertBtn.textContent;

        // Click "插入圖表" button on row 0 -> must add dedicated line series without touching ema10Series
        insertBtn.onclick({ stopPropagation: () => {} });
        const addedAfterFirst = __addedOverlaySeries.length;
        const removedAfterFirst = __removedOverlaySeries.length;
        const firstSeries = __addedOverlaySeries[0];
        const sameEma10Ref = (ema10Series === origEma10Ref);

        // Insert a second candidate -> must remove prior overlay series first
        insertMaRespectOverlaySeries(cand2);
        const addedAfterSecond = __addedOverlaySeries.length;
        const removedAfterSecond = __removedOverlaySeries.length;
        const firstRemovedMatches = (__removedOverlaySeries[0] === firstSeries);
        const secondSeries = __addedOverlaySeries[1];

        // Cleanup 1: closing panel removes active overlay series
        closeMaRespectPanelHandler();
        const removedAfterClose = __removedOverlaySeries.length;

        // Cleanup 2: switchSymbol removes active overlay series (and clears currentRawBars until next history load)
        const savedBars = currentRawBars.slice();
        insertMaRespectOverlaySeries(cand1);
        switchSymbol("NASDAQ:MSFT");
        const removedAfterSwitchSymbol = __removedOverlaySeries.length;

        // Cleanup 3: switchChartEngine removes active overlay series
        currentRawBars = savedBars;
        insertMaRespectOverlaySeries(cand1);
        switchChartEngine("C");
        const removedAfterSwitchEngine = __removedOverlaySeries.length;

        // Cleanup 4: switching timeframe to non-1D/1W via applyDateRange clears overlay series
        currentEngine = "A";
        activeTimeframe = "1D";
        currentRawBars = savedBars;
        insertMaRespectOverlaySeries(cand1);
        applyDateRange("5D");
        const removedAfterTimeframe = __removedOverlaySeries.length;

        return {
          insertBtnText,
          addedAfterFirst,
          removedAfterFirst,
          firstOpts: firstSeries ? firstSeries.opts : null,
          firstDataLen: firstSeries ? firstSeries._data.length : 0,
          sameEma10Ref,
          addedAfterSecond,
          removedAfterSecond,
          firstRemovedMatches,
          secondOpts: secondSeries ? secondSeries.opts : null,
          secondDataLen: secondSeries ? secondSeries._data.length : 0,
          removedAfterClose,
          removedAfterSwitchSymbol,
          removedAfterSwitchEngine,
          removedAfterTimeframe,
        };
        """
        out = _run_node_ma_probe(scenario)
        self.assertEqual(out["alertCalls"], 0)
        self.assertEqual(out["nonEmptyInnerHtmlWrites"], [])
        res = out["result"]
        self.assertEqual(res["insertBtnText"], "插入圖表")
        self.assertEqual(res["addedAfterFirst"], 1)
        self.assertEqual(res["removedAfterFirst"], 0)
        self.assertEqual(res["firstOpts"]["color"], "#26a69a")
        self.assertEqual(res["firstOpts"]["title"], "EMA14 (Respect)")
        self.assertGreater(res["firstDataLen"], 40)
        self.assertTrue(res["sameEma10Ref"])

        self.assertEqual(res["addedAfterSecond"], 2)
        self.assertEqual(res["removedAfterSecond"], 1)
        self.assertTrue(res["firstRemovedMatches"])
        self.assertEqual(res["secondOpts"]["color"], "#ef5350")
        self.assertEqual(res["secondOpts"]["title"], "SMA33 (Respect)")
        self.assertGreater(res["secondDataLen"], 20)

        self.assertEqual(res["removedAfterClose"], 2)
        self.assertEqual(res["removedAfterSwitchSymbol"], 3)
        self.assertEqual(res["removedAfterSwitchEngine"], 4)
        self.assertEqual(res["removedAfterTimeframe"], 5)


if __name__ == "__main__":
    unittest.main()
