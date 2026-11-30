from src.analysis.launches import LaunchTracker, format_launches, is_launch, outcome_stats
from src.config import settings
from tests.test_market import NOW, rec


def test_is_launch_and_outcomes():
    from src.analysis.market import extract
    assert is_launch(extract(rec("N", "NEW", 500, age_h=10), NOW))
    assert not is_launch(extract(rec("O", "OLD", 500, age_h=24 * 5), NOW))
    assert not is_launch(extract(rec("T", "THIN", 500, age_h=10, liq=5_000), NOW))
    rows = [{"price0": 1, "p1h": 2, "p6h": 1.5, "p24h": 0.2, "peak24h": 3},
            {"price0": 1, "p1h": 0.9, "p6h": 0.5, "p24h": None, "peak24h": 1.1}]
    st = outcome_stats(rows)
    assert st["p24h"]["n"] == 1 and st["no_price_24h"] == 1 and st["p1h"]["up50"] == 0.5
    assert st["peak"]["x2"] == 0.5
    txt = format_launches([{"symbol": "NEW", "age_days": 0.3, "mcap": 1e5, "liquidity": 3e4, "buy_share": 0.6,
                            "holders": 900, "chg_24h": 300}], st, 2)
    assert "بعد ساعة" in txt and "بلا سعر" in txt and "NEW" in txt
    assert "من الغد" in format_launches([], {}, 0)


class _Jup:
    def __init__(self, recs):
        self.recs = recs
        self.asked_high = None

    async def top_tokens_raw(self, cat, iv, limit):
        return self.recs

    async def prices(self, mints, high=True):
        self.asked_high = high
        return {m: {"price": 1.0} for m in mints}


class _DB:
    def __init__(self):
        self.saved, self.px = [], {}

    async def launch_mints(self, since_ts=None):
        return {m["mint"] for m in self.saved} if since_ts else {"KNOWN"}

    async def save_launches(self, ts, ms):
        self.saved += ms

    async def save_jup_prices(self, ts, prices):
        self.px.update(prices)


async def test_discover_and_track():
    import time
    now_h = (time.time() - NOW) / 3600
    recs = [rec("N1", "NEW", 500, age_h=10 - now_h), rec("N1", "NEW", 500, age_h=10 - now_h),
            rec("KNOWN", "K", 500, age_h=5 - now_h), rec("OLD", "O", 50, age_h=24 * 9 - now_h)]
    db, jup = _DB(), _Jup(recs)
    lt = LaunchTracker(db, jup, settings)
    assert await lt.discover() == 1 and db.saved[0]["mint"] == "N1"
    assert await lt.track() == 1 and db.px == {"N1": 1.0} and jup.asked_high is False
