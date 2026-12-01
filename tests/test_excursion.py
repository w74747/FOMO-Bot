from datetime import datetime, timezone

from src.analysis.excursion import excursion, format_excursions, group_positions


def t(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc)


def test_group_and_excursion():
    rows = [{"mint": "M", "symbol": "AAA", "side": "BUY", "price": 1.0, "usd": 20, "pnl_usd": None, "reason": "",
             "mode": "paper", "created_at": t(1000)},
            {"mint": "M", "symbol": "AAA", "side": "SELL", "price": 1.3, "usd": 13, "pnl_usd": 3.0,
             "reason": "الهدف 1", "mode": "paper", "created_at": t(5000)},
            {"mint": "M", "symbol": "AAA", "side": "SELL", "price": 1.2, "usd": 12, "pnl_usd": 2.0,
             "reason": "وقف متحرك", "mode": "paper", "created_at": t(9000)},
            {"mint": "S", "symbol": "SNP", "side": "BUY", "price": 1, "usd": 20, "mode": "snipe", "created_at": t(1)}]
    pos = group_positions(rows)
    assert len(pos) == 1 and pos[0]["pnl"] == 5.0 and pos[0]["closed"] == 9000
    cs = [(1000, 1, 1.05, 0.95, 1.0), (4000, 1.0, 1.5, 1.0, 1.4), (8000, 1.4, 1.4, 1.1, 1.2), (20000, 1.2, 2.0, 1.2, 1.9)]
    ex = excursion(pos[0], cs)
    assert abs(ex["realised"] - 0.25) < 1e-9 and abs(ex["peak_hold"] - 0.5) < 1e-9
    assert abs(ex["peak_day"] - 1.0) < 1e-9 and abs(ex["low_before_peak"] + 0.05) < 1e-9
    txt = format_excursions([ex], 1)
    assert "ما حققناه" in txt and "AAA +100%" in txt
    assert "لا توجد" in format_excursions([], 0)
