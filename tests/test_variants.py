from dataclasses import asdict

from src.analysis.variants import VARIANTS, format_variants, run_variant, variant_models
from src.config import settings
from src.trading.strategy import StrategyParams
from tests.test_finetest import series


def test_variants_run_and_differ():
    p = StrategyParams.from_settings(settings)
    hourly, fine = series(hours=700, period=30)
    f = fine[300 * 12:]
    cur = run_variant(hourly, f, p, 300_000, 20, 0.02)
    assert len(cur) >= 3
    trail = run_variant(hourly, f, p, 300_000, 20, 0.02, exit="trail", trail=0.12, time_mult=0)
    brk = run_variant(hourly, f, p, 300_000, 20, 0.02, entry="breakout")
    cut = run_variant(hourly, f, p, 300_000, 20, 0.02, hour_cut=True)
    assert trail and brk and cut is not None
    assert trail != cur


def test_variant_models_format():
    p = StrategyParams.from_settings(settings)
    ds = []
    for i, per in enumerate((26, 30, 34)):
        h, f = series(period=per)
        ds.append((f"pool{i}", [tuple(c) for c in h], [tuple(c) for c in f[-12 * 24 * 10:]], 300_000))
    res = variant_models(ds, asdict(p), 20, 0.02, {"bounce_pct": 0.02, "entry_slip": 0.007})
    assert res["pools"] == 3 and len(res["rows"]) == len(VARIANTS)
    assert "كسر القمة" in format_variants(res)


def test_fixed_take_profit_exit():
    from src.analysis.variants import TP_VARIANTS
    p = StrategyParams.from_settings(settings)
    hourly, fine = series(hours=700, period=30)
    f = fine[300 * 12:]
    r5 = run_variant(hourly, f, p, 300_000, 20, 0.02, exit="fixed", tp=0.05)
    assert r5 and max(r5) < 0.05                 # never more than the target minus costs
    ds = [("pool0", [tuple(c) for c in hourly], [tuple(c) for c in f], 300_000)]
    res = variant_models(ds, asdict(p), 20, 0.02, {"bounce_pct": 0.02, "entry_slip": 0.007}, variants=TP_VARIANTS)
    assert len(res["rows"]) == len(TP_VARIANTS)


def test_factor_analysis():
    from src.analysis.variants import factor_analysis, format_factors
    p = StrategyParams.from_settings(settings)
    ds = []
    for i, per in enumerate((24, 27, 30, 33, 36, 39)):
        h, f = series(hours=900, period=per)
        ds.append((f"pool{i}", [tuple(c) for c in h], [tuple(c) for c in f[-12 * 24 * 20:]], 300_000))
    res = factor_analysis(ds, asdict(p), 20, 0.02, {"bounce_pct": 0.02, "entry_slip": 0.007})
    assert res["n"] >= 30 and res["rows"]
    txt = format_factors(res)
    assert "يميز الصفقات الرابحة" in txt and "عمق الهبوط" in txt


def test_filter_models():
    from src.analysis.variants import FILTER_VARIANTS, filter_models, format_filters
    p = StrategyParams.from_settings(settings)
    ds = []
    for i, per in enumerate((24, 30, 36)):
        h, f = series(hours=900, period=per, amp=0.2)
        ds.append((f"pool{i}", [tuple(c) for c in h], [tuple(c) for c in f[-12 * 24 * 20:]], 300_000))
    res = filter_models(ds, asdict(p), 20, 0.02, {"bounce_pct": 0.02, "entry_slip": 0.007})
    assert len(res["rows"]) == len(FILTER_VARIANTS)
    base, deep = res["rows"][0]["all"]["n"], res["rows"][3]["all"]["n"]
    assert deep <= base
    assert "فلاتر الدخول" in format_filters(res)


def test_wave_band_keeps_a_coin_listed_until_it_falls_below_exit():
    from dataclasses import asdict
    from src.analysis.variants import band_models
    from src.config import settings
    from src.trading.strategy import StrategyParams
    from tests.test_finetest import series
    p = StrategyParams.from_settings(settings)
    ds = []
    for i, per in enumerate((26, 30, 34)):
        h, f = series(period=per)
        ds.append((f"pool{i}", [tuple(c) for c in h], [tuple(c) for c in f[-12 * 24 * 10:]], 300_000))
    res = band_models(ds, asdict(p), 20, 0.02, {"bounce_pct": 0.02, "entry_slip": 0.007})
    assert res["pools"] == 3 and len(res["rows"]) == 8
