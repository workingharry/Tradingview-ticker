"""Tests for the EMA/SMA support-resistance "respect" scanner in static/indicators.js.

Covers `scoreMaRespect` and `calcMaSupportResistance`: the regime-aware scoring
logic that finds which moving average (EMA or SMA) in a given period range has
most reliably acted as support/resistance *since its most recent role flip*.

Ported from `feat/ma-respect-scanner`'s `calcMARespectScores`, narrowed to a
default 10-50 period range and fixed to only score bars since the MA's last
decisive role change (the original branch's fixed-lookback window mixed a
prior regime's "right side" bars into the current regime's tally). Validated
against real market data (NVDA, SN, LFST, LIND) via
scratch/ema_support_resistance_scan.py before being ported here; these tests
cover the same synthetic regime-flip scenario plus edge cases.
"""

import json
import os
import shutil
import subprocess
import unittest


class TestMaSupportResistance(unittest.TestCase):
    """Verifies scoreMaRespect and calcMaSupportResistance in static/indicators.js."""

    def _run_indicators_node(self, js_expr):
        node_bin = shutil.which("node") or (
            "/opt/homebrew/bin/node" if os.path.exists("/opt/homebrew/bin/node") else None
        ) or (
            "/usr/local/bin/node" if os.path.exists("/usr/local/bin/node") else None
        )
        if not node_bin:
            self.skipTest("Node.js binary not found on system PATH")
        script = (
            "const ind = require('./static/indicators.js'); "
            f"const out = ({js_expr}); console.log(JSON.stringify(out));"
        )
        proc = subprocess.run([node_bin, "-e", script], capture_output=True, text=True, check=True)
        return json.loads(proc.stdout.strip())

    # -- Shared synthetic-data builder (mirrors scratch/ema_support_resistance_scan.py's
    #    validated synthetic regime-flip dataset: a clean EMA20 uptrend/support phase,
    #    a decisive breakdown bar, then a downtrend phase where EMA20 becomes a clean
    #    resistance that rallies repeatedly fail to reclaim). Built once in JS inside the
    #    node script so every test exercises the identical dataset the scan script used. --
    REGIME_FLIP_BARS_JS = """
        (function() {
            function mulberry32(a) {
                return function() {
                    let t = a += 0x6D2B79F5;
                    t = Math.imul(t ^ t >>> 15, t | 1);
                    t ^= t + Math.imul(t ^ t >>> 7, t | 61);
                    return ((t ^ t >>> 14) >>> 0) / 4294967296;
                };
            }
            const rand = mulberry32(11);
            let bars = [];
            let price = 100.0;
            for (let i = 0; i < 100; i++) {
                price += 0.4;
                const wobble = (i % 7 === 0) ? 1.5 : 0.2;
                const c = price - (i % 7 === 0 ? wobble : 0);
                bars.push({ time: i, open: c, high: c + 0.5, low: c - wobble, close: c });
            }
            price -= 6;
            bars.push({ time: 100, open: price + 3, high: price + 3, low: price - 1, close: price });

            function calcEmaAlignedQuick(closes, period) {
                const n = closes.length;
                const out = new Array(n).fill(null);
                if (n < period) return out;
                let seed = 0;
                for (let i = 0; i < period; i++) seed += closes[i];
                seed /= period;
                out[period - 1] = seed;
                let prev = seed;
                const k = 2 / (period + 1);
                for (let i = period; i < n; i++) {
                    prev = (closes[i] - prev) * k + prev;
                    out[i] = prev;
                }
                return out;
            }

            let closesSoFar = bars.map(b => b.close);
            let ema20Running = calcEmaAlignedQuick(closesSoFar, 20)[closesSoFar.length - 1];
            const k = 2 / 21;
            for (let i = 101; i < 141; i++) {
                let c, h, l;
                if (i % 6 === 0) {
                    c = ema20Running * 0.998;
                    h = ema20Running * 1.001;
                    l = c - 0.3;
                } else {
                    c = ema20Running * (1 - (rand() * 0.008 + 0.004));
                    h = c + 0.2;
                    l = c - 0.3;
                }
                bars.push({ time: i, open: c, high: h, low: l, close: c });
                ema20Running = (c - ema20Running) * k + ema20Running;
            }
            return bars;
        })()
    """

    def test_regime_detection_excludes_prior_regime_bars(self):
        """EMA20 flips support->resistance at bar 100; score must only cover bars 101-140,
        not the earlier uptrend bars where price closed above EMA20 (the pre-flip regime)."""
        res = self._run_indicators_node(f"""(() => {{
            const bars = {self.REGIME_FLIP_BARS_JS};
            return ind.scoreMaRespect(bars, "EMA", 20, {{ lookback: 60 }});
        }})()""")
        self.assertIsNotNone(res)
        self.assertEqual(res["maType"], "EMA")
        self.assertEqual(res["trend"], "below")  # now acting as resistance
        # Clean regime: zero bars closed back through resistance since the flip.
        self.assertEqual(res["wrongSideBars"], 0)
        self.assertEqual(res["score"], 1.0)
        self.assertGreaterEqual(res["touches"], 2)
        # regimeBars should be close to the 40 bars since the flip (not the full ~140-bar series).
        self.assertLess(res["regimeBars"], 45)
        self.assertGreater(res["regimeBars"], 30)

    def test_fixed_lookback_would_have_been_contaminated(self):
        """Sanity check that the synthetic dataset actually exercises the bug this scoring
        fixes: a fixed 60-bar lookback (not regime-aware) on the same data would show
        wrongSideBars > 0 because it spans back into the prior support regime."""
        res = self._run_indicators_node(f"""(() => {{
            const bars = {self.REGIME_FLIP_BARS_JS};
            // Simulate the OLD fixed-lookback approach by forcing the window to start
            // 60 bars back regardless of any regime flip (bars.length - 60).
            const closes = bars.map(b => b.close);
            const sparse = ind.calcEMA(bars, 20);
            const maValues = new Array(bars.length).fill(null);
            const sparseMap = {{}};
            for (const s of sparse) sparseMap[s.time] = s.value;
            for (let i = 0; i < bars.length; i++) {{
                const mv = sparseMap[bars[i].time];
                maValues[i] = (mv === undefined) ? null : mv;
            }}
            const windowStart = Math.max(19, bars.length - 60);
            let wrongSideBars = 0;
            for (let i = windowStart; i < bars.length; i++) {{
                const maVal = maValues[i];
                if (maVal === null) continue;
                if (bars[i].close >= maVal * 1.0025) wrongSideBars++;
            }}
            return {{ wrongSideBars: wrongSideBars }};
        }})()""")
        self.assertGreater(res["wrongSideBars"], 0)

    def test_returns_null_for_insufficient_touches(self):
        """A series that steadily diverges from its own EMA (steep ramp, tiny wicks) should
        never bring price's low back into the touch band, so touches stay below minTouches
        and the function must return null.

        (A flat/horizontal series at a fixed close is NOT a valid "non-touching" fixture:
        the touch band is defined relative to the MA value itself, e.g. maVal * 1.005 for a
        support test, so a flat close sitting exactly on a flat MA has low <= maVal * 1.005
        on every bar -- i.e. it "touches" on every bar by construction, confirmed by
        re-deriving the scoring logic in Python before writing this fix.)
        """
        res = self._run_indicators_node("""(() => {
            const bars = [];
            let price = 100.0;
            for (let i = 0; i < 30; i++) {
                price += 4.0;
                bars.push({ time: i, open: price, high: price + 0.05, low: price - 0.05, close: price });
            }
            return ind.scoreMaRespect(bars, "EMA", 20, { lookback: 60 });
        })()""")
        self.assertIsNone(res)

    def test_returns_null_when_insufficient_bars_for_period(self):
        res = self._run_indicators_node("""(() => {
            const bars = [];
            for (let i = 0; i < 15; i++) {
                bars.push({ time: i, open: 100, high: 101, low: 99, close: 100 + i });
            }
            return ind.scoreMaRespect(bars, "EMA", 20, { lookback: 60 });
        })()""")
        self.assertIsNone(res)

    def test_calc_ma_support_resistance_ranks_ema_over_sma_on_ties(self):
        """When score/cleanliness/sample-size tie, EMA must rank above SMA (matches the
        original feat/ma-respect-scanner tie-break rule: EMA reacts faster)."""
        res = self._run_indicators_node(f"""(() => {{
            const bars = {self.REGIME_FLIP_BARS_JS};
            return ind.calcMaSupportResistance(bars, {{ minPeriod: 10, maxPeriod: 50, topN: 50 }});
        }})()""")
        self.assertIsInstance(res, list)
        self.assertGreater(len(res), 0)
        # Find any two candidates with identical score/wrongSideBars/regimeBars/touches
        # and confirm EMA sorts first between them.
        for i in range(len(res) - 1):
            a, b = res[i], res[i + 1]
            same_tier = (
                a["score"] == b["score"]
                and a["wrongSideBars"] == b["wrongSideBars"]
                and a["regimeBars"] == b["regimeBars"]
                and a["touches"] == b["touches"]
            )
            if same_tier and a["maType"] != b["maType"]:
                self.assertEqual(a["maType"], "EMA")
                self.assertEqual(b["maType"], "SMA")

    def test_calc_ma_support_resistance_respects_ma_types_filter(self):
        """Passing maTypes: ["SMA"] must exclude all EMA candidates."""
        res = self._run_indicators_node(f"""(() => {{
            const bars = {self.REGIME_FLIP_BARS_JS};
            return ind.calcMaSupportResistance(bars, {{ minPeriod: 10, maxPeriod: 50, maTypes: ["SMA"], topN: 50 }});
        }})()""")
        self.assertIsInstance(res, list)
        for c in res:
            self.assertEqual(c["maType"], "SMA")

    def test_calc_ma_support_resistance_empty_for_no_qualifying_candidates(self):
        res = self._run_indicators_node("""(() => {
            const bars = [];
            // Steep linear ramp with negligible wicks: price diverges from every MA in the
            // 10-50 period range fast enough that none ever gets touched (see comment in
            // test_returns_null_for_insufficient_touches for why a flat series doesn't work).
            let price = 100.0;
            for (let i = 0; i < 80; i++) {
                price += 4.0;
                bars.push({ time: i, open: price, high: price + 0.05, low: price - 0.05, close: price });
            }
            return ind.calcMaSupportResistance(bars, { minPeriod: 10, maxPeriod: 50 });
        })()""")
        self.assertEqual(res, [])

    def test_period_boundary_min_and_max_are_honored(self):
        """A scan restricted to [48, 50] must never return a candidate outside that range."""
        res = self._run_indicators_node(f"""(() => {{
            const bars = {self.REGIME_FLIP_BARS_JS};
            return ind.calcMaSupportResistance(bars, {{ minPeriod: 48, maxPeriod: 50, topN: 50 }});
        }})()""")
        for c in res:
            self.assertGreaterEqual(c["period"], 48)
            self.assertLessEqual(c["period"], 50)


if __name__ == "__main__":
    unittest.main()
