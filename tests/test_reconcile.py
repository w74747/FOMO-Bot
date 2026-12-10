from dataclasses import asdict

from src.analysis.backtest import backtest
from src.analysis.reconcile import format_reconcile, reconcile
from src.analysis.waves import clean_candles
from src.config import settings
from src.data.models import Candle
from src.trading.strategy import StrategyParams
from tests.helpers import wave_candles

KW = {"bounce_pct": 0.02, "entry_slip": 0.007, "body_only": True}


def test_reconcile_matches_backtest_trades_and_flags_data_gaps():
    p = StrategyParams.from_settings(settings)
    raw = wave_candles(hours=700, period=30)
    cs = clean_candles(raw)
    detail = []
    backtest(cs, p.zigzag_pct, p, 300_000, 20, tx_fee_usd=0.02, trade_detail=detail, **KW)
    assert detail and {"entry_ts", "exit_ts", "fill", "ret", "reason"} <= set(detail[0])
    d = detail[0]
    lows = min(c.l for c in cs if d["entry_ts"] <= c.ts <= d["exit_ts"])
    actual = [
        # same trade as the back-test, but we stopped out at a price the candles never showed
        {"mint": "M", "symbol": "A", "opened_at": d["entry_ts"] + 600, "closed_at": d["exit_ts"] + 1800,
         "ret": -15.0, "reason": "وقف خسارة", "entry_price": d["fill"] * 1.01, "exit_price": lows * 0.9},
        # a trade where the back-test was flat
        {"mint": "M", "symbol": "B", "opened_at": cs[60].ts + 100, "closed_at": cs[62].ts,
         "ret": -5.0, "reason": "وقف زمني", "entry_price": cs[60].c, "exit_price": cs[62].c},
        {"mint": "X", "symbol": "C", "opened_at": cs[100].ts, "closed_at": cs[101].ts, "ret": 1.0,
         "reason": "الهدف 1", "entry_price": 1, "exit_price": 1},
    ]
    r = reconcile(actual, {"M": ([tuple(c) for c in raw], 300_000)}, asdict(p), 20, 0.02, KW)
    assert r["matched"] >= 1 and r["no_data"] == 1 and r["stops_unseen"] == 1
    assert abs(r["rows"][0]["entry_vs_bt"] - 1.0) < 1e-6
    txt = format_reconcile(r)
    assert "مطابقة" in txt and "لم تصل إليه شموع المجمع" in txt
    assert isinstance(Candle, type)


def test_shadow_states():
    from src.analysis.shadow import shadow_states
    p = StrategyParams.from_settings(settings)
    raw = [tuple(c) for c in wave_candles(hours=700, period=30)]
    res = shadow_states({"M": (raw, 300_000), "S": (raw[:50], 300_000)}, asdict(p), 20, 0.02, KW)
    assert res["S"] == {"ok": False, "why": "no_history"}
    m = res["M"]
    assert set(m) >= {"ok", "why"}
    if m["ok"]:
        assert m["stop"] < m["entry"] < m["tp1"] <= m["tp2"] and m["entry"] < m["ref_high"]


def test_replay_finds_arm_and_buy_on_minute_prices():
    from dataclasses import asdict
    from src.analysis.replay import format_replay, replay_coin
    from src.config import settings
    from src.trading.strategy import StrategyParams
    from tests.test_finetest import series
    p = StrategyParams.from_settings(settings)
    h, f = series(hours=900, period=30)
    raw = [tuple(c) for c in h]
    start, end = h[-72].ts, h[-1].ts
    prices = []
    for c in h[-72:]:                       # walk each hour o -> l -> h -> c in 15-minute steps
        for k, px in enumerate((c.o, c.l, c.h, c.c)):
            prices.append((c.ts + k * 900, px))
    res = replay_coin(raw, 300_000, prices, asdict(p), 20, 0.02,
                      {"bounce_pct": 0.02, "entry_slip": 0.007, "body_only": True}, start, end)
    assert res["minutes"] == len([x for x in prices if start <= x[0] < end])
    assert sum(res["why_hours"].values()) >= 70
    assert format_replay("X", res, [])
