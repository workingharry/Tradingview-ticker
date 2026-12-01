"""
Mega Phase 6 Unit Tests: Drawings & Price Lines Pipeline Hardening (S11)
Strict TDD verification for:
  S11-04: Drawing coordinate shift detection loop and scale mode render triggers
  S11-06: Quick price lines scoped per symbol in localStorage with 'ALERT (未啟用提醒)' label
  S11-07: switchSymbol resets currentDrawTool to cursor and clears drawingInProgress
  S11-10: Alt/Option keyboard shortcuts check e.code for macOS dead-key immunity
"""

import json
import subprocess
import unittest
from pathlib import Path


class TestMegaPhase6DrawingsAndLines(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.project_root = Path(__file__).resolve().parent.parent
        cls.app_js_path = cls.project_root / "static" / "app.js"
        if not cls.app_js_path.exists():
            raise FileNotFoundError(f"Missing {cls.app_js_path}")

    def _execute_node_eval(self, eval_js_snippet: str):
        harness = f"""
        const fs = require('fs');
        const vm = require('vm');
        const appCode = fs.readFileSync({json.dumps(str(self.app_js_path))}, 'utf8');

        const elements = {{}};
        function getOrCreateEl(id) {{
            if (!elements[id]) {{
                const listeners = {{}};
                const el = {{
                    _id: id,
                    _text: '',
                    _listeners: listeners,
                    title: '',
                    className: '',
                    style: {{}},
                    classList: {{
                        add: function() {{
                            var parts = (el.className || '').split(/\\s+/).filter(Boolean);
                            for (var ai = 0; ai < arguments.length; ai++) {{
                                if (parts.indexOf(arguments[ai]) === -1) parts.push(arguments[ai]);
                            }}
                            el.className = parts.join(' ');
                        }},
                        remove: function() {{
                            var rem = Array.prototype.slice.call(arguments);
                            var parts = (el.className || '').split(/\\s+/).filter(Boolean);
                            el.className = parts.filter(function(p) {{ return rem.indexOf(p) === -1; }}).join(' ');
                        }},
                        contains: function(c) {{ return (el.className || '').split(/\\s+/).indexOf(c) !== -1; }},
                        toggle: function(c, force) {{
                            if (force === undefined) force = !el.classList.contains(c);
                            if (force) el.classList.add(c); else el.classList.remove(c);
                        }}
                    }},
                    children: [],
                    appendChild: function(c) {{ el.children.push(c); }},
                    insertBefore: function(c, ref) {{ el.children.push(c); }},
                    addEventListener: function(evt, fn) {{
                        listeners[evt] = listeners[evt] || [];
                        listeners[evt].push(fn);
                    }},
                    removeEventListener: function() {{}},
                    dispatchEvent: function(evt, obj) {{
                        (listeners[evt] || []).forEach(function(fn) {{ fn(obj); }});
                    }},
                    getBoundingClientRect: function() {{
                        return {{ left: 0, top: 0, width: 800, height: 600 }};
                    }},
                    getContext: function() {{ return null; }},
                    setAttribute: function(k, v) {{ el[k] = v; if (k === 'id') {{ el._id = v; elements[v] = el; }} }},
                    getAttribute: function(k) {{ return el[k] || null; }},
                    querySelector: function(s) {{ return null; }},
                    querySelectorAll: function(s) {{ return []; }}
                }};
                Object.defineProperty(el, 'id', {{
                    get: function() {{ return this._id; }},
                    set: function(v) {{ this._id = v; elements[v] = this; }}
                }});
                Object.defineProperty(el, 'innerHTML', {{
                    get: function() {{ return this._html || ''; }},
                    set: function(v) {{
                        this._html = v;
                        if (v === '') {{
                            this.children = [];
                            this._text = '';
                        }}
                    }}
                }});
                Object.defineProperty(el, 'textContent', {{
                    get: function() {{
                        if (this._text !== undefined && this._text !== '') return this._text;
                        if (this.children.length > 0) {{
                            return this.children.map(c => c.textContent).join(' ');
                        }}
                        return this._text || '';
                    }},
                    set: function(v) {{ this._text = v; }}
                }});
                elements[id] = el;
            }}
            return elements[id];
        }}

        const storageStore = {{}};
        const keyListeners = [];
        const winListeners = {{}};

        const sandbox = {{
            window: {{
                addEventListener: function(evt, handler) {{
                    if (evt === 'keydown') keyListeners.push(handler);
                    winListeners[evt] = winListeners[evt] || [];
                    winListeners[evt].push(handler);
                }},
                removeEventListener: function() {{}},
                LightweightCharts: {{
                    LineStyle: {{ Solid: 0, Dotted: 1, Dashed: 2, LargeDashed: 3, SparseDotted: 4 }}
                }}
            }},
            document: {{
                hidden: false,
                getElementById: (id) => getOrCreateEl(id),
                querySelector: (s) => {{
                    if (s && s.startsWith('#')) return getOrCreateEl(s.slice(1));
                    return null;
                }},
                querySelectorAll: (s) => [],
                createElement: (t) => {{
                    const dynId = 'dynamic_' + Math.random();
                    return getOrCreateEl(dynId);
                }},
                addEventListener: function(evt, handler) {{
                    if (evt === 'keydown') keyListeners.push(handler);
                }},
                removeEventListener: () => {{}}
            }},
            fetch: function() {{ return Promise.reject(new Error("fetch unmocked")); }},
            AbortController: globalThis.AbortController || function() {{ this.signal = {{}}; this.abort = function() {{}}; }},
            localStorage: {{
                getItem: (k) => storageStore[k] || null,
                setItem: (k, v) => {{ storageStore[k] = String(v); }},
                removeItem: (k) => {{ delete storageStore[k]; }}
            }},
            sessionStorage: {{ getItem: () => null, setItem: () => {{}}, removeItem: () => {{}} }},
            navigator: {{ userAgent: 'node-test' }},
            location: {{ search: '', protocol: 'http:', host: '127.0.0.1:8000', origin: 'http://127.0.0.1:8000' }},
            addEventListener: function(evt, handler) {{
                if (evt === 'keydown') keyListeners.push(handler);
                winListeners[evt] = winListeners[evt] || [];
                winListeners[evt].push(handler);
            }},
            removeEventListener: () => {{}},
            console: console,
            Intl: Intl,
            Date: Date,
            setInterval: setInterval,
            clearInterval: clearInterval,
            setTimeout: setTimeout,
            clearTimeout: clearTimeout,
            _dispatchKeydown: function(evtObj) {{
                keyListeners.forEach(fn => fn(evtObj));
            }},
            _dispatchWindowEvent: function(evt, evtObj) {{
                (winListeners[evt] || []).forEach(fn => fn(evtObj));
            }}
        }};
        sandbox.globalThis = sandbox;
        sandbox.window = sandbox;
        sandbox.document = sandbox.document;
        sandbox.LightweightCharts = {{
            LineStyle: {{ Solid: 0, Dotted: 1, Dashed: 2, LargeDashed: 3, SparseDotted: 4 }}
        }};

        vm.createContext(sandbox);
        vm.runInContext(appCode, sandbox);

        const result = vm.runInContext(`(async () => {{
            {eval_js_snippet}
        }})()`, sandbox);

        result.then(val => {{
            console.log("JSON_OUTPUT_START" + JSON.stringify(val) + "JSON_OUTPUT_END");
        }}).catch(err => {{
            console.error(err);
            process.exit(1);
        }});
        """

        p = subprocess.run(["node", "-e", harness], capture_output=True, text=True)
        if p.returncode != 0:
            raise RuntimeError(f"Node execution failed with code {p.returncode}:\nStdout: {p.stdout}\nStderr: {p.stderr}")

        stdout = p.stdout
        start = stdout.find("JSON_OUTPUT_START")
        end = stdout.find("JSON_OUTPUT_END")
        if start == -1 or end == -1:
            raise ValueError(f"Could not parse JSON output from:\n{stdout}")
        return json.loads(stdout[start + len("JSON_OUTPUT_START"):end])

    def test_s11_04_drawing_coord_shift_and_scale_mode_render(self):
        """S11-04: Coordinate shift triggers scheduleDrawingRender; paused when hidden or 0 drawings; scale modes trigger render."""
        js_code = """
        var renderCallCount = 0;
        scheduleDrawingRender = function() {
            renderCallCount++;
        };

        // 1. When drawings is empty, checkDrawingCoordinateShift should do nothing
        drawings = [];
        latestBarData = { close: 100 };
        var coordY = 200;
        candleSeries = {
            priceToCoordinate: function(p) { return coordY * (p / 100); }
        };

        checkDrawingCoordinateShift();
        var callsWhenEmpty = renderCallCount;

        // 2. Add a drawing and run check: first run records coordinates
        drawings = [{ type: "trendline" }];
        checkDrawingCoordinateShift();
        var callsInitial = renderCallCount;

        // 3. Shift coordinate significantly (simulating y-scale shift or zoom)
        coordY = 250;
        checkDrawingCoordinateShift();
        var callsAfterShift = renderCallCount;

        // 4. Document hidden should pause checks
        document.hidden = true;
        coordY = 300;
        checkDrawingCoordinateShift();
        var callsWhenHidden = renderCallCount;
        document.hidden = false;

        // 5. Calling setPriceScaleMode and setAutoScale triggers scheduleDrawingRender
        chart = {
            priceScale: function() { return { applyOptions: function() {} }; }
        };
        var callsBeforeScale = renderCallCount;
        setPriceScaleMode("log");
        var callsAfterScaleMode = renderCallCount;
        setAutoScale(true);
        var callsAfterAutoScale = renderCallCount;

        return {
            callsWhenEmpty: callsWhenEmpty,
            callsInitial: callsInitial,
            callsAfterShift: callsAfterShift,
            callsWhenHidden: callsWhenHidden,
            callsBeforeScale: callsBeforeScale,
            callsAfterScaleMode: callsAfterScaleMode,
            callsAfterAutoScale: callsAfterAutoScale
        };
        """
        res = self._execute_node_eval(js_code)
        self.assertEqual(res["callsWhenEmpty"], 0)
        self.assertEqual(res["callsInitial"], 0)
        self.assertGreater(res["callsAfterShift"], res["callsInitial"])
        self.assertEqual(res["callsWhenHidden"], res["callsAfterShift"])
        self.assertGreater(res["callsAfterScaleMode"], res["callsBeforeScale"])
        self.assertGreater(res["callsAfterAutoScale"], res["callsAfterScaleMode"])

    def test_s11_06_quick_price_lines_scoped_per_symbol(self):
        """S11-06: Lines scoped per symbol in localStorage with 'ALERT (未啟用提醒)' title and restored on switch."""
        js_code = """
        var createdLines = [];
        var removedLines = [];
        candleSeries = {
            createPriceLine: function(opts) {
                var handle = { opts: opts, id: Math.random() };
                createdLines.push(handle);
                return handle;
            },
            removePriceLine: function(handle) {
                removedLines.push(handle);
            },
            setData: function() {}
        };
        loadHistory = function() {};
        updateSymbolMetrics = function() {};
        renderWatchlist = function() {};

        activeSymbol = "NASDAQ:NVDA";
        lastCrosshairPrice = 145.50;

        // Add regular price line (isAlert = false)
        _addQuickPriceLine(false);
        // Add alert price line (isAlert = true)
        _addQuickPriceLine(true);

        var nvdaStored = JSON.parse(localStorage.getItem("tv_price_lines_NASDAQ:NVDA"));
        var alertTitle = createdLines[1].opts.title;

        // Now switch symbol to AMEX:SPY
        switchSymbol("AMEX:SPY");

        var removedCountOnSwitch = removedLines.length;
        var activeHandlesOnSpy = tvPriceLineHandles.length;

        // Add a line on SPY
        lastCrosshairPrice = 580.0;
        _addQuickPriceLine(false);

        var spyStored = JSON.parse(localStorage.getItem("tv_price_lines_AMEX:SPY"));

        // Switch back to NVDA: should restore 2 lines from NVDA storage
        createdLines = [];
        switchSymbol("NASDAQ:NVDA");
        var restoredNvdaHandlesCount = tvPriceLineHandles.length;

        return {
            nvdaStoredCount: nvdaStored.length,
            alertTitle: alertTitle,
            removedCountOnSwitch: removedCountOnSwitch,
            activeHandlesOnSpy: activeHandlesOnSpy,
            spyStoredCount: spyStored.length,
            restoredNvdaHandlesCount: restoredNvdaHandlesCount
        };
        """
        res = self._execute_node_eval(js_code)
        self.assertEqual(res["nvdaStoredCount"], 2)
        self.assertEqual(res["alertTitle"], "ALERT (未啟用提醒)")
        self.assertEqual(res["removedCountOnSwitch"], 2)
        self.assertEqual(res["activeHandlesOnSpy"], 0)
        self.assertEqual(res["spyStoredCount"], 1)
        self.assertEqual(res["restoredNvdaHandlesCount"], 2)

    def test_s11_07_switch_symbol_resets_draw_tool_and_in_progress(self):
        """S11-07: switchSymbol clears drawingInProgress and resets currentDrawTool to cursor."""
        js_code = """
        candleSeries = { setData: function() {} };
        loadHistory = function() {};
        updateSymbolMetrics = function() {};
        renderWatchlist = function() {};

        currentDrawTool = "trendline";
        drawingInProgress = { type: "trendline", price1: 100, price2: 120 };

        switchSymbol("NASDAQ:AAPL");

        return {
            toolAfterSwitch: currentDrawTool,
            drawingInProgressAfterSwitch: drawingInProgress
        };
        """
        res = self._execute_node_eval(js_code)
        self.assertEqual(res["toolAfterSwitch"], "cursor")
        self.assertIsNone(res["drawingInProgressAfterSwitch"])

    def test_s11_10_alt_option_shortcuts_use_code_for_macos_deadkeys(self):
        """S11-10: Alt/Option shortcuts check e.code to work even when macOS dead-key produces special chars."""
        js_code = """
        initEventListeners();

        candleSeries = {
            createPriceLine: function(opts) {
                return { opts: opts };
            }
        };
        lastCrosshairPrice = 200.0;
        var toggleScreenerCalled = false;
        toggleScreenerModal = function() {
            toggleScreenerCalled = true;
        };

        // 1. Simulate Option+S on macOS: key is 'ß', code is 'KeyS'
        _dispatchKeydown({
            altKey: true,
            metaKey: false,
            ctrlKey: false,
            shiftKey: false,
            key: "ß",
            code: "KeyS",
            preventDefault: function() {}
        });

        // 2. Simulate Option+A on macOS: key is 'å', code is 'KeyA'
        _dispatchKeydown({
            altKey: true,
            metaKey: false,
            ctrlKey: false,
            shiftKey: false,
            key: "å",
            code: "KeyA",
            preventDefault: function() {}
        });

        var lastPriceLine = tvPriceLineHandles[tvPriceLineHandles.length - 1];

        return {
            toggleScreenerCalled: toggleScreenerCalled,
            lastPriceLineTitle: lastPriceLine ? lastPriceLine.opts.title : ""
        };
        """
        res = self._execute_node_eval(js_code)
        self.assertTrue(res["toggleScreenerCalled"])
        self.assertEqual(res["lastPriceLineTitle"], "ALERT (未啟用提醒)")

    def test_rr_box_coexistence_allows_drawing_lines_and_preserves_cursor_edit(self):
        """Regression test for P0 drawing bug:
        (a) With an existing risk-reward box on canvas, clicking inside the box with
            trendline / hline / ruler succeeds in adding new drawings.
        (b) In cursor mode, dragging R:R body and clicking close (X) still work.
        (c) In non-cursor mode, clicking directly on close (X) does NOT delete the R:R box.
        """
        js_code = """
        initEventListeners();

        chart = {
            timeScale: function() {
                return {
                    coordinateToTime: function(x) { return 1700000000 + Math.round(x) * 60; },
                    timeToCoordinate: function(t) { return (t - 1700000000) / 60; },
                    coordinateToLogical: function(x) { return Math.round(x / 10); }
                };
            }
        };
        candlestickSeries = {
            coordinateToPrice: function(y) { return 200 - y * 0.25; },
            priceToCoordinate: function(p) { return (200 - p) / 0.25; }
        };
        renderDrawingCanvas = function() {};
        activeSymbol = "NASDAQ:AXON";

        var rrBox = {
            type: "risk-reward",
            time: 1700012000,
            entryPrice: 150,
            targetPrice: 175,
            stopPrice: 125,
            boxLeft: 200,
            boxRight: 400,
            targetTop: 100,
            targetHeight: 100,
            stopTop: 200,
            stopHeight: 100,
            targetHandleY: 100,
            stopHandleY: 300,
            closeBtnX: 386,
            closeBtnY: 114
        };
        drawings = [rrBox];

        var canvasEl = document.getElementById("drawingCanvas");
        function clickAt(x, y) {
            canvasEl.dispatchEvent("mousedown", { clientX: x, clientY: y, ctrlKey: false, metaKey: false });
        }

        // (c) Non-cursor mode clicking directly on R:R close button X must NOT delete R:R box
        currentDrawTool = "trendline";
        clickAt(386, 114);
        var rrPreservedOnCloseClick = drawings.some(function(d) { return d.type === "risk-reward"; });
        var startedOverCloseBtn = Boolean(drawingInProgress && drawingInProgress.type === "trendline");

        // (a1) Complete trendline second click inside R:R box body
        clickAt(320, 220);
        var countAfterTrendline = drawings.length;
        var dragDuringTrendline = isDraggingHandle;

        // (a2) Horizontal line inside R:R box body
        currentDrawTool = "hline";
        clickAt(280, 180);
        var countAfterHline = drawings.length;

        // (a3) Ruler two clicks inside R:R box body
        currentDrawTool = "ruler";
        clickAt(240, 150);
        clickAt(340, 240);
        var countAfterRuler = drawings.length;
        var typesAdded = drawings.slice(1).map(function(d) { return d.type; });

        // (b1) Cursor mode dragging R:R body
        currentDrawTool = "cursor";
        clickAt(260, 160);
        var dragHandleInCursor = isDraggingHandle ? isDraggingHandle.handle : null;
        canvasEl.dispatchEvent("mousemove", { clientX: 280, clientY: 140 });
        var entryAfterDrag = rrBox.entryPrice;
        _dispatchWindowEvent("mouseup", {});
        var dragClearedAfterMouseup = isDraggingHandle === null;

        // (b2) Cursor mode clicking X deletes R:R box
        clickAt(386, 114);
        var rrCountAfterCursorClose = drawings.filter(function(d) { return d.type === "risk-reward"; }).length;

        return {
            rrPreservedOnCloseClick: rrPreservedOnCloseClick,
            startedOverCloseBtn: startedOverCloseBtn,
            countAfterTrendline: countAfterTrendline,
            dragDuringTrendline: dragDuringTrendline,
            countAfterHline: countAfterHline,
            countAfterRuler: countAfterRuler,
            typesAdded: typesAdded,
            dragHandleInCursor: dragHandleInCursor,
            entryMovedUp: entryAfterDrag > 150,
            dragClearedAfterMouseup: dragClearedAfterMouseup,
            rrCountAfterCursorClose: rrCountAfterCursorClose
        };
        """
        res = self._execute_node_eval(js_code)
        self.assertTrue(res["rrPreservedOnCloseClick"])
        self.assertTrue(res["startedOverCloseBtn"])
        self.assertEqual(res["countAfterTrendline"], 2)
        self.assertIsNone(res["dragDuringTrendline"])
        self.assertEqual(res["countAfterHline"], 3)
        self.assertEqual(res["countAfterRuler"], 4)
        self.assertEqual(res["typesAdded"], ["trendline", "hline", "ruler"])
        self.assertEqual(res["dragHandleInCursor"], "body")
        self.assertTrue(res["entryMovedUp"])
        self.assertTrue(res["dragClearedAfterMouseup"])
        self.assertEqual(res["rrCountAfterCursorClose"], 0)

    def test_switch_tool_clears_hover_cursor_classes(self):
        """Fix 1: switching from cursor to a non-cursor drawing tool clears stale hover cursor classes."""
        js_code = """
        var origQsa = document.querySelectorAll;
        var cursorBtn = document.createElement('button');
        cursorBtn.setAttribute('data-tool', 'cursor');
        cursorBtn.classList.add('draw-tool-btn', 'active');
        var trendBtn = document.createElement('button');
        trendBtn.setAttribute('data-tool', 'trendline');
        trendBtn.classList.add('draw-tool-btn');
        document.querySelectorAll = function(sel) {
            if (sel && sel.indexOf('.draw-tool-btn') !== -1) return [cursorBtn, trendBtn];
            return origQsa ? origQsa(sel) : [];
        };

        initEventListeners();

        var canvasEl = document.getElementById('drawingCanvas');
        canvasEl.classList.add('interactive', 'cursor-pointer', 'cursor-move', 'cursor-ns-resize');

        // Clicking trendline button must remove all cursor-* hover classes immediately
        trendBtn.onclick();
        var afterBtnClick = {
            tool: currentDrawTool,
            hasDrawingActive: canvasEl.classList.contains('drawing-active'),
            hasPointer: canvasEl.classList.contains('cursor-pointer'),
            hasMove: canvasEl.classList.contains('cursor-move'),
            hasNsResize: canvasEl.classList.contains('cursor-ns-resize')
        };

        // Re-adding stale hover class and triggering chartContainer mousemove must also clear it
        canvasEl.classList.add('cursor-pointer');
        document.getElementById('chartContainer').dispatchEvent('mousemove', { clientX: 100, clientY: 100 });
        var afterMousemove = {
            hasPointer: canvasEl.classList.contains('cursor-pointer'),
            hasInteractive: canvasEl.classList.contains('interactive')
        };

        return { afterBtnClick: afterBtnClick, afterMousemove: afterMousemove };
        """
        res = self._execute_node_eval(js_code)
        self.assertEqual(res["afterBtnClick"]["tool"], "trendline")
        self.assertTrue(res["afterBtnClick"]["hasDrawingActive"])
        self.assertFalse(res["afterBtnClick"]["hasPointer"])
        self.assertFalse(res["afterBtnClick"]["hasMove"])
        self.assertFalse(res["afterBtnClick"]["hasNsResize"])
        self.assertFalse(res["afterMousemove"]["hasPointer"])
        self.assertTrue(res["afterMousemove"]["hasInteractive"])

    def test_esc_cancels_in_progress_drawing_before_resetting_tool(self):
        """Fix 2: first Esc cancels drawingInProgress while keeping tool; second Esc resets to cursor."""
        js_code = """
        initEventListeners();

        var canvasEl = document.getElementById('drawingCanvas');
        currentDrawTool = 'trendline';
        canvasEl.classList.add('drawing-active');
        drawingInProgress = { type: 'trendline', step: 1, time1: 1700000000, price1: 150, currentX: 120, currentY: 200 };
        var renderCalls = 0;
        renderDrawingCanvas = function() { renderCalls++; };

        // First Escape: cancels drawingInProgress, preserves trendline tool and drawing-active
        _dispatchKeydown({ key: 'Escape', metaKey: false, ctrlKey: false, altKey: false });
        var afterFirstEsc = {
            drawingInProgress: drawingInProgress,
            tool: currentDrawTool,
            hasDrawingActive: canvasEl.classList.contains('drawing-active'),
            renderCalls: renderCalls
        };

        // Second Escape (when drawingInProgress is null): closes modals and resets tool to cursor
        document.getElementById('indicatorModal').style.display = 'flex';
        _dispatchKeydown({ key: 'Escape', metaKey: false, ctrlKey: false, altKey: false });
        var afterSecondEsc = {
            drawingInProgress: drawingInProgress,
            tool: currentDrawTool,
            hasDrawingActive: canvasEl.classList.contains('drawing-active'),
            modalDisplay: document.getElementById('indicatorModal').style.display
        };

        return { afterFirstEsc: afterFirstEsc, afterSecondEsc: afterSecondEsc };
        """
        res = self._execute_node_eval(js_code)
        self.assertIsNone(res["afterFirstEsc"]["drawingInProgress"])
        self.assertEqual(res["afterFirstEsc"]["tool"], "trendline")
        self.assertTrue(res["afterFirstEsc"]["hasDrawingActive"])
        self.assertGreaterEqual(res["afterFirstEsc"]["renderCalls"], 1)

        self.assertIsNone(res["afterSecondEsc"]["drawingInProgress"])
        self.assertEqual(res["afterSecondEsc"]["tool"], "cursor")
        self.assertFalse(res["afterSecondEsc"]["hasDrawingActive"])
        self.assertEqual(res["afterSecondEsc"]["modalDisplay"], "none")

    def test_rr_box_clamps_right_to_canvas_bounds_without_mutating_stored_fields(self):
        """Fix 3: R:R boxRight clamps within canvas width and hit-testing respects clamped bounds without altering stored prices/time."""
        js_code = """
        initEventListeners();

        var canvasEl = document.getElementById('drawingCanvas');
        canvasEl.width = 1000;
        canvasEl.height = 600;
        canvasEl.clientWidth = 1000;
        canvasEl.clientHeight = 600;
        var rects = [];
        var mockCtx = {
            clearRect: function() {},
            save: function() {},
            restore: function() {},
            beginPath: function() {},
            moveTo: function() {},
            lineTo: function() {},
            stroke: function() {},
            fill: function() {},
            arc: function() {},
            setLineDash: function() {},
            fillRect: function() {},
            strokeRect: function(x, y, w, h) { rects.push({ x: x, y: y, w: w, h: h }); },
            fillText: function() {},
            lineJoin: 'round',
            lineCap: 'round',
            fillStyle: '',
            strokeStyle: '',
            lineWidth: 1,
            font: '',
            textAlign: 'left',
            textBaseline: 'alphabetic'
        };
        canvasEl.getContext = function() { return mockCtx; };

        chart = {
            timeScale: function() {
                return {
                    timeToCoordinate: function(t) { return t === 1700012000 ? 900 : 100; }
                };
            }
        };
        candlestickSeries = {
            coordinateToPrice: function(y) { return 200 - y * 0.25; },
            priceToCoordinate: function(p) { return (200 - p) / 0.25; }
        };

        var rrBox = {
            type: 'risk-reward',
            time: 1700012000,
            entryPrice: 150,
            targetPrice: 175,
            stopPrice: 125
        };
        drawings = [rrBox];
        renderDrawingCanvas();

        // Hover / hit-test outside canvas (> boxRight) must not hit body
        currentDrawTool = 'cursor';
        canvasEl.dispatchEvent('mousedown', { clientX: 1020, clientY: 150, ctrlKey: false, metaKey: false });
        var dragOutside = isDraggingHandle;
        isDraggingHandle = null;

        // Hit-test inside clamped box must hit body
        canvasEl.dispatchEvent('mousedown', { clientX: 950, clientY: 150, ctrlKey: false, metaKey: false });
        var dragInside = isDraggingHandle ? isDraggingHandle.handle : null;
        isDraggingHandle = null;

        return {
            boxLeft: rrBox.boxLeft,
            boxRight: rrBox.boxRight,
            canvasWidth: canvasEl.width,
            rectWidths: rects.map(function(r) { return r.w; }),
            storedEntry: rrBox.entryPrice,
            storedTarget: rrBox.targetPrice,
            storedStop: rrBox.stopPrice,
            storedTime: rrBox.time,
            dragOutside: dragOutside,
            dragInside: dragInside
        };
        """
        res = self._execute_node_eval(js_code)
        self.assertEqual(res["boxLeft"], 900)
        self.assertLessEqual(res["boxRight"], res["canvasWidth"])
        self.assertTrue(all(r_w <= res["canvasWidth"] - 900 for r_w in res["rectWidths"]))
        self.assertEqual(res["storedEntry"], 150)
        self.assertEqual(res["storedTarget"], 175)
        self.assertEqual(res["storedStop"], 125)
        self.assertEqual(res["storedTime"], 1700012000)
        self.assertIsNone(res["dragOutside"])
        self.assertEqual(res["dragInside"], "body")

    def test_whitespace_drawing_time_projection_interpolation_and_stability(self):
        """Fix 4: right whitespace clicks save projected epoch time, render without jump on new bar, interpolate mid-range gaps, and survive 1D->1W->1h->1D."""
        js_code = """
        initEventListeners();

        // Build 10 daily bars ending Friday 2026-06-12T14:30:00Z (1781274600)
        var tfDay = 86400;
        var baseT = 1781274600 - 9 * tfDay;
        var dailyBars = [];
        for (var i = 0; i < 10; i++) {
            dailyBars.push({ time: baseT + i * tfDay, open: 100 + i, high: 102 + i, low: 99 + i, close: 101 + i });
        }

        function makeMockChart(bars) {
            var barByTime = {};
            bars.forEach(function(b, idx) { barByTime[b.time] = idx; });
            return {
                timeScale: function() {
                    return {
                        coordinateToTime: function(x) {
                            var idx = Math.round((x - 100) / 20);
                            if (idx >= 0 && idx < bars.length) return bars[idx].time;
                            return null;
                        },
                        coordinateToLogical: function(x) {
                            return (x - 100) / 20;
                        },
                        timeToCoordinate: function(t) {
                            if (barByTime[t] !== undefined) return 100 + barByTime[t] * 20;
                            return null;
                        },
                        logicalToCoordinate: function(l) {
                            return 100 + l * 20;
                        }
                    };
                }
            };
        }

        activeTimeframe = '1D';
        activeSymbol = 'NASDAQ:AXON';
        currentRawBars = dailyBars.slice();
        candleSeries = { data: function() { return currentRawBars; }, coordinateToPrice: function(y) { return 200 - y * 0.25; }, priceToCoordinate: function(p) { return (200 - p) / 0.25; } };
        candlestickSeries = candleSeries;
        chart = makeMockChart(currentRawBars);

        var canvasEl = document.getElementById('drawingCanvas');
        currentDrawTool = 'trendline';
        // Click 1 at logical 11 (2 bars right of idx 9 -> x = 100 + 11*20 = 320)
        // Click 2 at logical 14 (5 bars right of idx 9 -> x = 100 + 14*20 = 380)
        canvasEl.dispatchEvent('mousedown', { clientX: 320, clientY: 160, ctrlKey: false, metaKey: false });
        canvasEl.dispatchEvent('mousedown', { clientX: 380, clientY: 120, ctrlKey: false, metaKey: false });

        var tl = drawings.find(function(d) { return d.type === 'trendline'; });
        var expectedT1 = dailyBars[9].time + 2 * tfDay;
        var expectedT2 = dailyBars[9].time + 5 * tfDay;

        var tsBefore = chart.timeScale();
        var x1Before = safeTimeToCoordinate(tsBefore, tl.time1, getMainTimeAxis(), 86400);
        var x2Before = safeTimeToCoordinate(tsBefore, tl.time2, getMainTimeAxis(), 86400);

        // (a) Append new daily bar at T_last + 1 day -> position of whitespace drawing MUST NOT jump
        dailyBars.push({ time: dailyBars[9].time + tfDay, open: 111, high: 112, low: 110, close: 111 });
        currentRawBars = dailyBars.slice();
        chart = makeMockChart(currentRawBars);
        var x1After1Bar = safeTimeToCoordinate(chart.timeScale(), tl.time1, getMainTimeAxis(), 86400);
        var x2After1Bar = safeTimeToCoordinate(chart.timeScale(), tl.time2, getMainTimeAxis(), 86400);

        // (a2) Weekend gap: jump forward by +3 days past original Friday (Monday bar arrives -> expectedT1 falls strictly between Friday idx 9 and Monday idx 10)
        var gapBars = dailyBars.slice(0, 10);
        gapBars.push({ time: dailyBars[9].time + 3 * tfDay, open: 112, high: 113, low: 111, close: 112 });
        currentRawBars = gapBars;
        chart = makeMockChart(currentRawBars);
        var x1WeekendInterp = safeTimeToCoordinate(chart.timeScale(), tl.time1, getMainTimeAxis(), 86400);

        // (b) Switch 1D -> 1W -> 1h -> 1D: coordinates remain finite and non-null
        activeTimeframe = '1W';
        var weeklyBars = [
            { time: dailyBars[2].time, open: 100, high: 105, low: 99, close: 104 },
            { time: dailyBars[9].time, open: 104, high: 112, low: 103, close: 110 }
        ];
        currentRawBars = weeklyBars;
        chart = makeMockChart(currentRawBars);
        var x1Weekly = safeTimeToCoordinate(chart.timeScale(), tl.time1, getMainTimeAxis(), 604800);
        var x2Weekly = safeTimeToCoordinate(chart.timeScale(), tl.time2, getMainTimeAxis(), 604800);

        activeTimeframe = '1h';
        var hourlyBars = [];
        for (var hi = 0; hi < 8; hi++) {
            hourlyBars.push({ time: dailyBars[9].time + hi * 3600, open: 110, high: 111, low: 109, close: 110 });
        }
        currentRawBars = hourlyBars;
        chart = makeMockChart(currentRawBars);
        var x1Hourly = safeTimeToCoordinate(chart.timeScale(), tl.time1, getMainTimeAxis(), 3600);

        activeTimeframe = '1D';
        currentRawBars = dailyBars.slice(0, 10);
        chart = makeMockChart(currentRawBars);
        var x1BackDaily = safeTimeToCoordinate(chart.timeScale(), tl.time1, getMainTimeAxis(), 86400);

        return {
            tl: tl,
            expectedT1: expectedT1,
            expectedT2: expectedT2,
            x1Before: x1Before,
            x2Before: x2Before,
            x1After1Bar: x1After1Bar,
            x2After1Bar: x2After1Bar,
            x1WeekendInterp: x1WeekendInterp,
            x1Weekly: x1Weekly,
            x2Weekly: x2Weekly,
            x1Hourly: x1Hourly,
            x1BackDaily: x1BackDaily
        };
        """
        res = self._execute_node_eval(js_code)
        self.assertEqual(res["tl"]["time1"], res["expectedT1"])
        self.assertEqual(res["tl"]["time2"], res["expectedT2"])
        self.assertEqual(res["x1Before"], 320)
        self.assertEqual(res["x2Before"], 380)
        self.assertEqual(res["x1After1Bar"], res["x1Before"])
        self.assertEqual(res["x2After1Bar"], res["x2Before"])
        self.assertIsNotNone(res["x1WeekendInterp"])
        self.assertGreater(res["x1WeekendInterp"], 280)
        self.assertLess(res["x1WeekendInterp"], 300)
        self.assertIsNotNone(res["x1Weekly"])
        self.assertIsNotNone(res["x2Weekly"])
        self.assertGreater(res["x2Weekly"], res["x1Weekly"])
        self.assertIsNotNone(res["x1Hourly"])
        self.assertEqual(res["x1BackDaily"], res["x1Before"])

    def test_drag_to_draw_and_short_click_fallback_without_breaking_cursor(self):
        """Fix 5: >= 6px drag completes trendline/ruler on mouseup; < 6px preserves two-click flow; cursor drag untouched."""
        js_code = """
        initEventListeners();

        chart = {
            timeScale: function() {
                return {
                    coordinateToTime: function(x) { return 1700000000 + Math.round(x) * 60; },
                    timeToCoordinate: function(t) { return (t - 1700000000) / 60; },
                    coordinateToLogical: function(x) { return Math.round(x / 10); }
                };
            }
        };
        candlestickSeries = {
            coordinateToPrice: function(y) { return 200 - y * 0.25; },
            priceToCoordinate: function(p) { return (200 - p) / 0.25; }
        };
        renderDrawingCanvas = function() {};
        activeSymbol = 'NASDAQ:AXON';
        drawings = [];

        var canvasEl = document.getElementById('drawingCanvas');

        // 1) Drag >= 6px with trendline completes on mouseup
        currentDrawTool = 'trendline';
        canvasEl.dispatchEvent('mousedown', { clientX: 120, clientY: 200, button: 0, ctrlKey: false, metaKey: false });
        canvasEl.dispatchEvent('mousemove', { clientX: 240, clientY: 140 });
        _dispatchWindowEvent('mouseup', { clientX: 240, clientY: 140, button: 0, ctrlKey: false, metaKey: false });
        var afterDragTrendline = {
            count: drawings.length,
            type: drawings[0] ? drawings[0].type : null,
            inProgress: drawingInProgress
        };

        // 2) Drag >= 6px with ruler completes on mouseup
        currentDrawTool = 'ruler';
        canvasEl.dispatchEvent('mousedown', { clientX: 150, clientY: 220, button: 0, ctrlKey: false, metaKey: false });
        canvasEl.dispatchEvent('mousemove', { clientX: 260, clientY: 180 });
        _dispatchWindowEvent('mouseup', { clientX: 260, clientY: 180, button: 0, ctrlKey: false, metaKey: false });
        var afterDragRuler = {
            count: drawings.length,
            type: drawings[1] ? drawings[1].type : null,
            inProgress: drawingInProgress
        };

        // 3) Short click (< 6px) preserves two-click flow for trendline
        currentDrawTool = 'trendline';
        canvasEl.dispatchEvent('mousedown', { clientX: 300, clientY: 200, button: 0, ctrlKey: false, metaKey: false });
        _dispatchWindowEvent('mouseup', { clientX: 303, clientY: 202, button: 0, ctrlKey: false, metaKey: false });
        var midTwoClick = {
            count: drawings.length,
            step: drawingInProgress ? drawingInProgress.step : null
        };
        canvasEl.dispatchEvent('mousedown', { clientX: 420, clientY: 150, button: 0, ctrlKey: false, metaKey: false });
        _dispatchWindowEvent('mouseup', { clientX: 420, clientY: 150, button: 0, ctrlKey: false, metaKey: false });
        var afterTwoClick = {
            count: drawings.length,
            inProgress: drawingInProgress
        };

        // 4) Cursor mode drag does not create trendlines or interfere with R:R dragging
        currentDrawTool = 'cursor';
        var countBeforeCursor = drawings.length;
        canvasEl.dispatchEvent('mousedown', { clientX: 100, clientY: 100, button: 0, ctrlKey: false, metaKey: false });
        _dispatchWindowEvent('mouseup', { clientX: 250, clientY: 250, button: 0, ctrlKey: false, metaKey: false });
        var countAfterCursor = drawings.length;

        return {
            afterDragTrendline: afterDragTrendline,
            afterDragRuler: afterDragRuler,
            midTwoClick: midTwoClick,
            afterTwoClick: afterTwoClick,
            countBeforeCursor: countBeforeCursor,
            countAfterCursor: countAfterCursor
        };
        """
        res = self._execute_node_eval(js_code)
        self.assertEqual(res["afterDragTrendline"]["count"], 1)
        self.assertEqual(res["afterDragTrendline"]["type"], "trendline")
        self.assertIsNone(res["afterDragTrendline"]["inProgress"])
        self.assertEqual(res["afterDragRuler"]["count"], 2)
        self.assertEqual(res["afterDragRuler"]["type"], "ruler")
        self.assertIsNone(res["afterDragRuler"]["inProgress"])
        self.assertEqual(res["midTwoClick"]["count"], 2)
        self.assertEqual(res["midTwoClick"]["step"], 1)
        self.assertEqual(res["afterTwoClick"]["count"], 3)
        self.assertIsNone(res["afterTwoClick"]["inProgress"])
        self.assertEqual(res["countAfterCursor"], res["countBeforeCursor"])

    def test_rr_mode_reverts_to_cursor_after_place_and_edits_existing_box(self):
        """Placing R:R reverts tool to cursor; clicking/dragging existing R:R box in risk-reward mode edits it instead of adding a duplicate."""
        js_code = """
        var origQsa = document.querySelectorAll;
        var cursorBtn = document.createElement('button');
        cursorBtn.setAttribute('data-tool', 'cursor');
        cursorBtn.classList.add('draw-tool-btn', 'active');
        var rrBtn = document.createElement('button');
        rrBtn.setAttribute('data-tool', 'risk-reward');
        rrBtn.classList.add('draw-tool-btn');
        document.querySelectorAll = function(sel) {
            if (sel && sel.indexOf('.draw-tool-btn') !== -1) return [cursorBtn, rrBtn];
            return origQsa ? origQsa(sel) : [];
        };

        initEventListeners();

        chart = {
            timeScale: function() {
                return {
                    coordinateToTime: function(x) { return 1700000000 + Math.round(x) * 60; },
                    timeToCoordinate: function(t) { return (t - 1700000000) / 60; },
                    coordinateToLogical: function(x) { return Math.round(x / 10); }
                };
            }
        };
        candlestickSeries = {
            coordinateToPrice: function(y) { return 200 - y * 0.25; },
            priceToCoordinate: function(p) { return (200 - p) / 0.25; }
        };
        var fakeRenderCalls = 0;
        renderDrawingCanvas = function() {
            fakeRenderCalls++;
            drawings.forEach(function(d) {
                if (d.type === 'risk-reward') {
                    var xLeft = (d.time - 1700000000) / 60;
                    var yE = (200 - d.entryPrice) / 0.25;
                    var yT = (200 - d.targetPrice) / 0.25;
                    var yS = (200 - d.stopPrice) / 0.25;
                    d.boxLeft = Math.max(10, xLeft);
                    d.boxRight = d.boxLeft + 200;
                    d.targetTop = Math.min(yT, yE);
                    d.targetHeight = Math.abs(yT - yE);
                    d.stopTop = Math.min(yS, yE);
                    d.stopHeight = Math.abs(yS - yE);
                    d.targetHandleY = yT;
                    d.stopHandleY = yS;
                    d.closeBtnX = d.boxRight - 14;
                    d.closeBtnY = d.targetTop + 14;
                }
            });
        };
        activeSymbol = 'NASDAQ:AXON';
        drawings = [];
        var canvasEl = document.getElementById('drawingCanvas');

        // 1) Select R:R tool and click empty chart -> places 1 box and reverts tool back to cursor
        rrBtn.onclick();
        canvasEl.dispatchEvent('mousedown', { clientX: 200, clientY: 200, button: 0, ctrlKey: false, metaKey: false });
        _dispatchWindowEvent('mouseup', { clientX: 200, clientY: 200, button: 0 });
        var afterPlace = {
            count: drawings.length,
            tool: currentDrawTool,
            cursorBtnActive: cursorBtn.classList.contains('active'),
            rrBtnActive: rrBtn.classList.contains('active'),
            hasDrawingActive: canvasEl.classList.contains('drawing-active')
        };

        // 2) Re-select R:R tool and drag target handle of existing R:R box -> edits targetPrice, does NOT add 2nd box
        var box = drawings[0];
        var origTarget = box.targetPrice;
        rrBtn.onclick();
        canvasEl.dispatchEvent('mousedown', { clientX: box.boxLeft + 80, clientY: box.targetHandleY, button: 0, ctrlKey: false, metaKey: false });
        var dragTargetHandle = isDraggingHandle ? isDraggingHandle.handle : null;
        canvasEl.dispatchEvent('mousemove', { clientX: box.boxLeft + 80, clientY: box.targetHandleY - 40 });
        _dispatchWindowEvent('mouseup', { clientX: box.boxLeft + 80, clientY: box.targetHandleY - 40, button: 0 });
        var afterTargetDrag = {
            count: drawings.length,
            targetChanged: box.targetPrice > origTarget,
            dragCleared: isDraggingHandle === null
        };

        // 3) Still in R:R mode: drag body -> edits entryPrice, does NOT add 2nd box
        var origEntry = box.entryPrice;
        canvasEl.dispatchEvent('mousedown', { clientX: box.boxLeft + 50, clientY: box.targetTop + 20, button: 0, ctrlKey: false, metaKey: false });
        var dragBodyHandle = isDraggingHandle ? isDraggingHandle.handle : null;
        canvasEl.dispatchEvent('mousemove', { clientX: box.boxLeft + 50, clientY: box.targetTop + 40 });
        _dispatchWindowEvent('mouseup', { clientX: box.boxLeft + 50, clientY: box.targetTop + 40, button: 0 });
        var afterBodyDrag = {
            count: drawings.length,
            entryChanged: box.entryPrice < origEntry
        };

        // 4) Still in R:R mode: click on X does NOT delete box and does NOT create duplicate
        canvasEl.dispatchEvent('mousedown', { clientX: box.closeBtnX, clientY: box.closeBtnY, button: 0, ctrlKey: false, metaKey: false });
        _dispatchWindowEvent('mouseup', { clientX: box.closeBtnX, clientY: box.closeBtnY, button: 0 });
        var countAfterCloseInRrMode = drawings.length;

        // 5) Still in R:R mode: click OUTSIDE existing box -> adds 2nd R:R box and reverts to cursor
        canvasEl.dispatchEvent('mousedown', { clientX: 600, clientY: 240, button: 0, ctrlKey: false, metaKey: false });
        _dispatchWindowEvent('mouseup', { clientX: 600, clientY: 240, button: 0 });
        var afterSecondPlace = {
            count: drawings.length,
            tool: currentDrawTool
        };

        return {
            afterPlace: afterPlace,
            dragTargetHandle: dragTargetHandle,
            afterTargetDrag: afterTargetDrag,
            dragBodyHandle: dragBodyHandle,
            afterBodyDrag: afterBodyDrag,
            countAfterCloseInRrMode: countAfterCloseInRrMode,
            afterSecondPlace: afterSecondPlace
        };
        """
        res = self._execute_node_eval(js_code)
        self.assertEqual(res["afterPlace"]["count"], 1)
        self.assertEqual(res["afterPlace"]["tool"], "cursor")
        self.assertTrue(res["afterPlace"]["cursorBtnActive"])
        self.assertFalse(res["afterPlace"]["rrBtnActive"])
        self.assertFalse(res["afterPlace"]["hasDrawingActive"])
        self.assertEqual(res["dragTargetHandle"], "target")
        self.assertEqual(res["afterTargetDrag"]["count"], 1)
        self.assertTrue(res["afterTargetDrag"]["targetChanged"])
        self.assertTrue(res["afterTargetDrag"]["dragCleared"])
        self.assertEqual(res["dragBodyHandle"], "body")
        self.assertEqual(res["afterBodyDrag"]["count"], 1)
        self.assertTrue(res["afterBodyDrag"]["entryChanged"])
        self.assertEqual(res["countAfterCloseInRrMode"], 1)
        self.assertEqual(res["afterSecondPlace"]["count"], 2)
        self.assertEqual(res["afterSecondPlace"]["tool"], "cursor")

    def test_cross_timeframe_interpolation_and_offscreen_rr_not_clamped(self):
        js_code = """
        var axisTimes = [1700000000, 1700604800, 1701209600]; // weekly bars
        var ts = {
            timeToCoordinate: function(t) {
                var idx = axisTimes.indexOf(t);
                if (idx === -1) return null;
                return idx * 100;
            },
            logicalToCoordinate: function(l) {
                // Lightweight Charts 4.2.0 returns 0 for non-integer logical indices!
                if (Math.floor(l) !== l) return 0;
                return l * 100;
            }
        };
        var midDay = 1700302400; // halfway between bar 0 and bar 1
        var interpCoord = safeTimeToCoordinate(ts, midDay, axisTimes, 604800);
        var exactZeroCoord = safeTimeToCoordinate(ts, axisTimes[0], axisTimes, 604800);

        // Offscreen-left R:R box must not be clamped to x=10
        initEventListeners();
        var dc = document.getElementById("drawingCanvas");
        dc.clientWidth = 1000;
        dc.clientHeight = 500;
        dc.width = 1000;
        dc.height = 500;
        var noop = function() {};
        dc.getContext = function() {
            return {
                clearRect: noop, save: noop, restore: noop, beginPath: noop, moveTo: noop,
                lineTo: noop, stroke: noop, fill: noop, arc: noop, setLineDash: noop,
                fillRect: noop, strokeRect: noop, fillText: noop
            };
        };
        chart = {
            timeScale: function() {
                return {
                    timeToCoordinate: function(t) { return t === 1690000000 ? -500 : 200; },
                    logicalToCoordinate: function(l) { return l < 0 ? -500 : 200; }
                };
            }
        };
        candlestickSeries = {
            priceToCoordinate: function(p) { return 300 - p; },
            coordinateToPrice: function(y) { return 300 - y; }
        };
        currentRawBars = axisTimes.map(function(t) { return { time: t, open: 100, high: 110, low: 90, close: 105 }; });
        var offscreenRr = {
            type: "risk-reward",
            time: 1690000000,
            entryPrice: 100,
            targetPrice: 115,
            stopPrice: 94,
            boxLeft: 999,
            boxRight: 1200
        };
        drawings = [offscreenRr];
        renderDrawingCanvas();

        return {
            interpCoord: interpCoord,
            exactZeroCoord: exactZeroCoord,
            offscreenLeft: offscreenRr.boxLeft,
            offscreenRight: offscreenRr.boxRight
        };
        """
        res = self._execute_node_eval(js_code)
        self.assertAlmostEqual(res["interpCoord"], 50.0, delta=0.5)
        self.assertEqual(res["exactZeroCoord"], 0)
        self.assertIsNone(res["offscreenLeft"])
        self.assertIsNone(res["offscreenRight"])


if __name__ == "__main__":
    unittest.main()
