"""Stage D2 UI & security regression tests for BYOK API Settings, NL Screener & Free Intel."""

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
STYLE_CSS_PATH = PROJECT_ROOT / "static" / "style.css"

SUPPORTED_PROVIDER_IDS = (
    "openrouter",
    "gemini",
    "sec_edgar",
    "finnhub",
    "fmp",
    "alphavantage",
    "alpaca",
    "polygon",
)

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


def _run_node_probe(scenario_js: str) -> dict:
    """Runs static/app.js in a hermetic Node VM DOM trap for UI behavior and XSS verification."""
    harness = (
        """
    const fs = require("fs");
    const vm = require("vm");
    const appCode = fs.readFileSync(APP_JS_PATH_PLACEHOLDER, "utf8");

    const nonEmptyInnerHtmlWrites = [];
    const createdTags = [];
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
        href: "",
        target: "",
        rel: "",
        _textContent: "",
        _innerHTML: "",
        style: { setProperty: function() {}, cssText: "" },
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
        addEventListener: function() {},
        removeEventListener: function() {},
        focus: function() {},
        getBoundingClientRect: function() { return { top: 0, left: 0, width: 100, height: 20 }; }
      };
      Object.defineProperty(el, "firstChild", {
        get: function() { return el.children.length > 0 ? el.children[0] : null; }
      });
      Object.defineProperty(el, "innerHTML", {
        get: function() { return el._innerHTML; },
        set: function(val) {
          const s = String(val);
          el._innerHTML = s;
          if (s !== "") {
            nonEmptyInnerHtmlWrites.push({ id: el.id, value: s });
          } else {
            el.children = [];
          }
        }
      });
      Object.defineProperty(el, "textContent", {
        get: function() { return el._textContent; },
        set: function(val) {
          el._textContent = String(val);
          if (val === "") el.children = [];
        }
      });
      return el;
    }

    const elementsById = {};
    function getOrCreate(id) {
      if (!elementsById[id]) elementsById[id] = makeTrapEl(id);
      return elementsById[id];
    }

    const storage = {
      _data: {},
      get length() { return Object.keys(this._data).length; },
      key: function(i) { return Object.keys(this._data)[i] || null; },
      getItem: function(k) { return Object.prototype.hasOwnProperty.call(this._data, k) ? this._data[k] : null; },
      setItem: function(k, v) { this._data[k] = String(v); },
      removeItem: function(k) { delete this._data[k]; }
    };

    const document = {
      body: makeTrapEl("body"),
      addEventListener: function() {},
      removeEventListener: function() {},
      getElementById: function(id) { return getOrCreate(id); },
      querySelector: function() { return null; },
      querySelectorAll: function() { return []; },
      createElement: function(tag) {
        createdTags.push(String(tag).toLowerCase());
        const e = makeTrapEl("");
        e.tagName = String(tag).toUpperCase();
        return e;
      }
    };

    const window = {
      location: { host: "127.0.0.1:8000", origin: "http://127.0.0.1:8000", protocol: "http:", search: "" },
      addEventListener: function() {},
      removeEventListener: function() {},
      innerWidth: 1440,
      innerHeight: 900,
      matchMedia: function() { return { matches: false, addEventListener: function() {} }; }
    };

    const sandbox = {
      window,
      self: window,
      document,
      navigator: {},
      localStorage: storage,
      sessionStorage: storage,
      console: { log: function() {}, warn: function() {}, error: function() {}, debug: function() {} },
      alert: function() { alertCalls += 1; },
      setTimeout: function(fn) { return 1; },
      clearTimeout: function() {},
      setInterval: function() { return 1; },
      clearInterval: function() {},
      requestAnimationFrame: function() { return 1; },
      AbortController: function() { this.signal = {}; this.abort = function() {}; },
      WebSocket: function() { this.close = function() {}; },
      ResizeObserver: function() { this.observe = function() {}; this.disconnect = function() {}; },
      fetch: function() { return Promise.resolve({ ok: true, json: function() { return Promise.resolve({}); } }); },
      encodeURIComponent,
      decodeURIComponent,
      Intl,
      Math,
      Date,
      JSON,
      Array,
      Object,
      Number,
      String,
      Boolean,
      RegExp,
      Map,
      Set,
      Promise,
      Error,
      isFinite,
      isNaN,
      parseFloat,
      parseInt
    };
    sandbox.globalThis = sandbox;
    sandbox.window.document = document;
    sandbox.window.alert = sandbox.alert;
    sandbox.window.fetch = function(u, o) { return sandbox.fetch(u, o); };
    sandbox.__elementsById = elementsById;
    sandbox.__storage = storage;

    vm.createContext(sandbox);
    vm.runInContext(appCode, sandbox);

    const scenarioSrc = "(async function() { const payload = " + """ + json.dumps(json.dumps(XSS_PAYLOAD)) + """ + ";\\n" + """ + json.dumps(scenario_js) + """ + "\\n})()";
    vm.runInContext(scenarioSrc, sandbox).then(function(extra) {
      console.log(JSON.stringify({
        alertCalls,
        nonEmptyInnerHtmlWrites,
        createdTags,
        storageKeys: Object.assign({}, storage._data),
        extra
      }));
    }).catch(function(err) {
      console.error(err);
      process.exit(1);
    });
    """
    ).replace("APP_JS_PATH_PLACEHOLDER", json.dumps(str(APP_JS_PATH)))

    node_env = os.environ.copy()
    node_env["PATH"] = f"/opt/homebrew/bin:/usr/local/bin:{node_env.get('PATH', '')}"
    proc = subprocess.run(["node", "-e", harness], capture_output=True, text=True, timeout=20, env=node_env)
    if proc.returncode != 0:
        raise AssertionError(f"Node harness failed: {proc.stderr}")
    lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
    return json.loads(lines[-1])


class TestStaticAppApiSettingsStageD2(unittest.TestCase):
    """Verifies Stage D2 DOM ids, CSS states, zero-innerHTML XSS hygiene, and JS behaviors."""

    @classmethod
    def setUpClass(cls):
        cls.html = INDEX_HTML_PATH.read_text(encoding="utf-8")
        cls.js = APP_JS_PATH.read_text(encoding="utf-8")
        cls.css = STYLE_CSS_PATH.read_text(encoding="utf-8")

    def test_a4_buttons_visible_and_toggle_preserved(self):
        self.assertIn('id="fundamentalsBtn"', self.html)
        self.assertIn('id="aiLensBtn"', self.html)
        self.assertNotIn('id="fundamentalsBtn" style="display: none;"', self.html)
        self.assertNotIn('id="aiLensBtn" style="display: none;"', self.html)
        self.assertIn('id="chkShowAnalysisTools"', self.html)
        self.assertIn("chkShowAnalysisTools.onchange", self.js)
        self.assertIn("showAnalysisTools: true", self.js)

    def test_stage_d2_dom_ids_and_provider_controls_present(self):
        required_ids = [
            "apiSettingsBtn",
            "apiStatusDot",
            "apiSettingsModal",
            "aiRoutingPriority",
            "aiRoutingOpenRouterModel",
            "aiRoutingZeroCostOnly",
            "saveAiRoutingBtn",
            "screenerNlInput",
            "screenerNlParseBtn",
            "screenerAiModelTag",
            "fundIntelGrid",
            "fundIntelShortRatio",
            "fundIntelCboeIv",
            "fundIntelCboePc",
            "fundIntelSecSummary",
            "fundIntelSecFilings",
            "fundIntelFred10y",
            "fundIntelFredRegime",
            "fundIntelNewsList",
        ]
        for dom_id in required_ids:
            self.assertIn(f'id="{dom_id}"', self.html, f"Missing DOM id #{dom_id} in static/index.html")

        # Every supported provider has Status card + Test + Save + Delete buttons
        for pid in SUPPORTED_PROVIDER_IDS:
            self.assertIn(f'id="apiCard_{pid}"', self.html)
            self.assertIn(f'id="apiCurrent_{pid}"', self.html)
            self.assertIn(f'id="apiBadge_{pid}"', self.html)
            self.assertIn(f'id="apiTestBtn_{pid}"', self.html)
            self.assertIn(f'id="apiSaveBtn_{pid}"', self.html)
            self.assertIn(f'id="apiDeleteBtn_{pid}"', self.html)
            if pid == "sec_edgar":
                self.assertIn('id="apiConfigUa_sec_edgar"', self.html)
            else:
                self.assertIn(f'type="password" id="apiKeyInput_{pid}"', self.html)

        self.assertIn('type="password" id="apiSecretInput_alpaca"', self.html)

    def test_stage_d2_css_supports_themes_and_provider_states(self):
        for selector in (
            ".api-settings-dialog",
            ".provider-card.status-tested-ok",
            ".provider-card.status-tested-fail",
            ".provider-card.status-configured-untested",
            ".provider-test-badge.badge-ok",
            ".provider-test-badge.badge-fail",
            ".screener-nl-bar",
            ".intel-grid",
            ':root[data-theme="light"] .provider-card',
        ):
            self.assertIn(selector, self.css, f"Missing CSS selector {selector}")

    def test_new_d2_controllers_use_zero_innerhtml_and_never_store_keys_in_web_storage(self):
        d2_functions = (
            "resetFreeIntelGrid",
            "renderSymbolFreeIntel",
            "fetchSymbolFreeIntel",
            "applyScreenerCriteriaToInputs",
            "applyScreenerNlResult",
            "runScreenerNlParse",
            "fetchScreenerAiSummary",
            "clearApiSettingsPasswordInputs",
            "renderSingleProviderStatus",
            "updateTopApiStatusDot",
            "renderIntegrationsStatus",
            "refreshApiSettingsStatus",
            "handleSaveAiRouting",
            "handleProviderIntegrationAction",
        )
        for fn_name in d2_functions:
            block = _extract_js_function_block(self.js, fn_name)
            self.assertIsNone(
                re.search(r"\.innerHTML\s*=", block),
                f"D2 function {fn_name} must not assign .innerHTML (XSS rule)",
            )
            self.assertIsNone(
                re.search(r"(localStorage|sessionStorage|safeSetStorage)\s*\.\s*setItem|safeSetStorage\(", block),
                f"D2 function {fn_name} must never write credentials or preferences to browser storage",
            )

        # Whole app.js innerHTML check: every assignment line in app.js only writes "" (empty reset)
        for lineno, line in enumerate(self.js.splitlines(), start=1):
            if ".innerHTML" in line and "=" in line:
                if re.search(r"\.innerHTML\s*=", line):
                    self.assertRegex(
                        line.strip(),
                        r'\.innerHTML\s*=\s*"";?$',
                        f"Unexpected non-empty .innerHTML assignment at static/app.js:{lineno}: {line.strip()}",
                    )

    def test_openrouter_routed_label_and_https_url_sanitizer(self):
        scenario = """
        const orLabel = formatModelSourceLabel("nvidia/nemotron-3-ultra-550b-a55b:free", "openrouter", "nvidia/nemotron-3-ultra-550b-a55b:free");
        const rbLabel = formatModelSourceLabel(null, "rule_based");
        const gemLabel = formatModelSourceLabel("gemini-2.5-flash", "gemini");
        return {
          orLabel,
          rbLabel,
          gemLabel,
          goodHttps: sanitizeHttpsUrl("https://finnhub.io/news/nvda-q4"),
          badJs: sanitizeHttpsUrl("javascript:alert(1)"),
          badHttp: sanitizeHttpsUrl("http://example.com/news"),
          badQuote: sanitizeHttpsUrl("https://example.com/\\"onclick=alert(1)"),
        };
        """
        res = _run_node_probe(scenario)
        extra = res["extra"]
        self.assertEqual(extra["orLabel"], "🤖 nvidia/nemotron-3-ultra-550b-a55b:free (via openrouter/free)")
        self.assertEqual(extra["rbLabel"], "Rule-Based (Offline)")
        self.assertEqual(extra["gemLabel"], "gemini-2.5-flash")
        self.assertEqual(extra["goodHttps"], "https://finnhub.io/news/nvda-q4")
        self.assertIsNone(extra["badJs"])
        self.assertIsNone(extra["badHttp"])
        self.assertIsNone(extra["badQuote"])

    def test_key_install_clears_input_never_touches_storage_and_renders_xss_safely(self):
        scenario = """
        const calls = [];
        document.getElementById("apiKeyInput_openrouter").value = "sk-or-v1-secret-test-9999";
        fetch = function(url, opts) {
          calls.push({ url: String(url), method: (opts && opts.method) || "GET", body: opts && opts.body ? JSON.parse(opts.body) : null });
          if (String(url).indexOf("/api/integrations/openrouter") !== -1) {
            return Promise.resolve({
              ok: true,
              json: function() {
                return Promise.resolve({
                  status: "ok",
                  provider: {
                    providerId: "openrouter",
                    configured: true,
                    keyLast4: "9999",
                    maskedKey: "****9999",
                    source: "keychain",
                    lastTestOk: true
                  }
                });
              }
            });
          }
          if (String(url) === "/api/integrations") {
            return Promise.resolve({
              ok: true,
              json: function() {
                return Promise.resolve({
                  status: "ok",
                  storageBackend: "keychain",
                  aiRouting: { priority: "openrouter_first", openrouterModel: "openrouter/free", zeroCostOnly: true },
                  providers: [
                    { providerId: "openrouter", configured: true, maskedKey: "****9999", source: "keychain", lastTestOk: true }
                  ]
                });
              }
            });
          }
          return Promise.resolve({ ok: true, json: function() { return Promise.resolve({}); } });
        };

        // Call handleProviderIntegrationAction via DOM onclick binding or global hook: trigger save
        initEventListeners();
        // Trigger save programmatically via direct function call in closure scope
        handleProviderIntegrationAction("openrouter", "save");
        await Promise.resolve();
        await Promise.resolve();
        await Promise.resolve();

        // Render untrusted free intel + Finnhub news links (one https, one javascript:)
        renderSymbolFreeIntel({
          shortVolume: { status: "ok", short_pct: 48.2, session_date: payload },
          optionsFlow: { status: "ok", atm_iv_pct: 42.5, put_call_volume_ratio: 0.72, put_call_oi_ratio: 0.88 },
          secFundamentals: { status: "ok", fundamentals: { revenue_yoy_pct: 84.1, roe_pct: 52.3 }, filings: { form4_count_30d: 3, form8k_count_30d: 1, latest_10q_date: "2026-11-15" } },
          macro: { status: "ok", dgs10: 4.18, t10y2y: 0.22, hy_oas: 3.05, yield_curve: "NORMAL" },
          sources: { sec_edgar: { status: "ok" }, finnhub: { status: "ok" } },
          latencyMs: 35,
          providerInsights: {
            finnhub: {
              status: "ok",
              metrics: { roe_ttm: 45.2 },
              news: [
                { headline: payload, url: "https://finnhub.io/article/safe-1", datetime: "2026-11-30" },
                { headline: "Unsafe Bad Link", url: "javascript:alert(1)", datetime: "2026-11-30" }
              ]
            }
          }
        });

        const newsChildren = document.getElementById("fundIntelNewsList").children;
        return {
          calls,
          inputAfterSave: document.getElementById("apiKeyInput_openrouter").value,
          currentDisplay: document.getElementById("apiCurrent_openrouter").textContent,
          badgeDisplay: document.getElementById("apiBadge_openrouter").textContent,
          shortSubText: document.getElementById("fundIntelShortSub").textContent,
          fred10yText: document.getElementById("fundIntelFred10y").textContent,
          newsItems: newsChildren.map(function(ch) { return { tag: ch.tagName, href: ch.href || "", text: ch.textContent }; })
        };
        """
        res = _run_node_probe(scenario)
        self.assertEqual(res["alertCalls"], 0)
        self.assertEqual(res["nonEmptyInnerHtmlWrites"], [])
        self.assertNotIn("img", res["createdTags"])

        # Secrets MUST NOT touch localStorage or sessionStorage
        serialized_storage = json.dumps(res["storageKeys"])
        self.assertNotIn("sk-or-v1-secret-test-9999", serialized_storage)
        self.assertNotIn("9999", serialized_storage)

        extra = res["extra"]
        self.assertEqual(extra["inputAfterSave"], "")
        self.assertIn("****9999", extra["currentDisplay"])
        self.assertIn("Keychain", extra["currentDisplay"])
        self.assertIn("已驗證", extra["badgeDisplay"])
        self.assertIn(XSS_PAYLOAD, extra["shortSubText"])
        self.assertEqual(extra["fred10yText"], "10Y 4.18%")

        # Safe link is <a> with https://, malicious link rendered as plain <span> without href
        self.assertEqual(len(extra["newsItems"]), 2)
        self.assertEqual(extra["newsItems"][0]["tag"], "A")
        self.assertEqual(extra["newsItems"][0]["href"], "https://finnhub.io/article/safe-1")
        self.assertIn(XSS_PAYLOAD, extra["newsItems"][0]["text"])
        self.assertEqual(extra["newsItems"][1]["tag"], "SPAN")
        self.assertEqual(extra["newsItems"][1]["href"], "")

    def test_screener_nl_parse_applies_criteria_updates_model_tag_and_triggers_scan(self):
        scenario = """
        const scanPayloads = [];
        document.getElementById("screenerNlInput").value = "Stage 2 RS>=88 VCP 波動收縮";
        fetch = function(url, opts) {
          if (String(url).indexOf("/api/screener/nl-parse") !== -1) {
            return Promise.resolve({
              ok: true,
              json: function() {
                return Promise.resolve({
                  status: "ok",
                  universe: "us_momentum",
                  criteria: {
                    stage2_only: true,
                    min_rs_rating: 88,
                    max_pct_from_52w_high: 12,
                    atr_squeeze_only: true
                  },
                  explanation: payload,
                  model_used: "nvidia/nemotron-3-ultra-550b-a55b:free",
                  routedModel: "nvidia/nemotron-3-ultra-550b-a55b:free",
                  provider: "openrouter",
                  source: "openrouter"
                });
              }
            });
          }
          if (String(url).indexOf("/api/screener/scan") !== -1) {
            scanPayloads.push(JSON.parse(opts.body));
            return Promise.resolve({
              ok: true,
              json: function() {
                return Promise.resolve({
                  status: "ok",
                  elapsed_ms: 12,
                  total_scanned: 40,
                  matched_count: 1,
                  benchmark_status: { symbol: "SPY", close: 590, regime: "STAGE_2" },
                  items: []
                });
              }
            });
          }
          return Promise.resolve({ ok: true, json: function() { return Promise.resolve({}); } });
        };

        runScreenerNlParse();
        await Promise.resolve();
        await Promise.resolve();
        await Promise.resolve();
        await Promise.resolve();

        return {
          rsVal: document.getElementById("scMinRsRating").value,
          maxHighVal: document.getElementById("scMaxPctFromHigh").value,
          stage2Checked: document.getElementById("scStage2Only").checked,
          universeVal: document.getElementById("screenerUniverseSelect").value,
          nlStatusText: document.getElementById("screenerNlStatus").textContent,
          modelTagText: document.getElementById("screenerAiModelTag").textContent,
          scanPayloads
        };
        """
        res = _run_node_probe(scenario)
        self.assertEqual(res["alertCalls"], 0)
        self.assertEqual(res["nonEmptyInnerHtmlWrites"], [])
        extra = res["extra"]
        self.assertEqual(extra["rsVal"], 88)
        self.assertEqual(extra["maxHighVal"], 12)
        self.assertTrue(extra["stage2Checked"])
        self.assertEqual(extra["universeVal"], "us_momentum")
        self.assertEqual(extra["nlStatusText"], XSS_PAYLOAD)
        self.assertEqual(
            extra["modelTagText"],
            "Model: 🤖 nvidia/nemotron-3-ultra-550b-a55b:free (via openrouter/free)",
        )
        self.assertEqual(len(extra["scanPayloads"]), 1)
        self.assertEqual(extra["scanPayloads"][0]["criteria"]["min_rs_rating"], 88)
        self.assertTrue(extra["scanPayloads"][0]["criteria"]["atr_squeeze_only"])


if __name__ == "__main__":
    unittest.main()
