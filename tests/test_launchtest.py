from src.analysis.launchtest import format_launch_study, launch_study, simulate


def _path(t0, seq, step=300):
    return [(t0 + i * step, p) for i, p in enumerate(seq)]


def test_simulate_trailing_and_stop_and_dead():
    t0 = 1_000_000
    up = _path(t0, [1.0, 1.5, 2.0, 3.0, 2.3, 2.0])          # trail 20% from 3.0 -> exit at 2.3
    r, why = simulate(up, t0, stop=0.25, trail=0.20, max_h=24, cost=0.0)
    assert why == "trail" and abs(r - 1.3) < 1e-9
    down = _path(t0, [1.0, 0.9, 0.7])
    r, why = simulate(down, t0, stop=0.25, trail=0.20, max_h=24, cost=0.0)
    assert why == "stop" and abs(r + 0.3) < 1e-9
    dead = _path(t0, [1.0, 1.1]) + [(t0 + 4 * 3600, 1.0)]
    r, why = simulate(dead, t0, stop=0.25, trail=0.20, max_h=24, cost=0.0)
    assert why == "dead" and r < -0.8


def test_simulate_half_at_target_then_breakeven():
    t0 = 1_000_000
    p = _path(t0, [1.0, 2.1, 1.5, 0.99])
    r, why = simulate(p, t0, stop=0.25, trail=0.5, max_h=24, tp=1.0, cost=0.0)
    assert abs(r - (0.5 * 1.1 + 0.5 * -0.01)) < 1e-9


def test_launch_study_runs():
    t0 = 1_000_000
    launches, prices = [], {}
    for i in range(30):
        m = f"M{i}"
        launches.append({"mint": m, "first_seen": t0 + i * 3600, "price0": 1.0, "liq0": 50_000, "mcap0": 2e5,
                         "age_days": 0.3, "buy_share0": 0.6, "holders0": 900, "data": {
                             "audit": {"mintAuthorityDisabled": True, "freezeAuthorityDisabled": True,
                                       "topHoldersPercentage": 20}}})
        seq = [1.0, 1.4, 2.2, 1.6] if i % 3 == 0 else [1.0, 0.8, 0.6]
        prices[m] = _path(t0 + i * 3600, seq)
    res = launch_study(launches, prices)
    assert res["n"] == 30 and res["rows"]
    assert "اختبار القنص" in format_launch_study(res)
