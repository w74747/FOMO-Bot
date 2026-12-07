from dataclasses import asdict

from src.analysis.signals import GATES, format_signals, signal_study
from src.config import settings
from src.trading.strategy import StrategyParams
from tests.test_finetest import series


def test_signal_study_runs_with_flow_holders_and_smart():
    p = StrategyParams.from_settings(settings)
    ds, flows, holders = [], {}, {}
    for i, per in enumerate((26, 30, 34, 28, 32)):
        h, f = series(period=per)
        f = f[-12 * 24 * 10:]
        pool, mint = f"pool{i}", f"mint{i}"
        ds.append((pool, mint, [tuple(c) for c in h], [tuple(c) for c in f], 300_000))
        # a trade every 5 min over the whole period, buyers alternate with a smart wallet
        flows[pool] = [(c.ts, "buy" if k % 2 else "sell", 100.0 + k % 7, "SMART" if k % 5 == 0 else f"w{k}")
                       for k, c in enumerate(f)]
        holders[mint] = [(c.ts, 1000 + k) for k, c in enumerate(f[::12])]
    res = signal_study(ds, asdict(p), 20, 0.02, {"bounce_pct": 0.02, "entry_slip": 0.007},
                       flows, holders, {"SMART": "e1"})
    assert res["pools"] == 5 and len(res["gates"]) == len(GATES)
    assert res["cov"]["trades"] > 0 and res["cov"]["flow_ok"] > 0 and res["cov"]["holders"] > 0
    assert len(res["rules"]) == 6
    txt = format_signals(res)
    assert "التغطية" in txt and "وقف زمني" in txt


def test_signal_study_without_flow_data():
    p = StrategyParams.from_settings(settings)
    h, f = series(period=30)
    ds = [("pool0", "m0", [tuple(c) for c in h], [tuple(c) for c in f[-12 * 24 * 10:]], 300_000)]
    res = signal_study(ds, asdict(p), 20, 0.02, {}, {}, {}, {})
    assert res["cov"]["flow_ok"] == 0
    assert format_signals(res)
