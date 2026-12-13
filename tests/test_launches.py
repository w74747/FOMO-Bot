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


class _State:
    def __init__(self):
        self.meta = {}

    async def get_meta(self, k):
        return self.meta.get(k)

    async def set_meta(self, k, v):
        self.meta[k] = v


class _SnipeDB:
    def __init__(self):
        self.opened, self.closed = [], []

    async def snipe_mints(self):
        return set()

    async def snipe_open(self, mint, symbol, ts):
        self.opened.append(mint)

    async def snipe_close(self, mint, ts, entry, exit_px, peak, ret, pnl, reason, info):
        self.closed.append((mint, round(ret, 4), reason))

    async def snipe_closed_since(self, ts):
        return [{"pnl_usd": 4.0, "ret": 0.2}]


class _SnipeJup:
    def __init__(self, recs):
        self.recs, self.price = recs, None

    async def top_tokens_raw(self, cat, iv, limit):
        return self.recs

    async def prices(self, mints, high=True):
        return {m: {"price": self.price} for m in mints} if self.price else {}


async def test_sniper_buys_safe_launch_and_trails():
    import time
    from src.analysis.launches import LaunchSniper
    now_h = (time.time() - NOW) / 3600
    good = rec("G", "GOOD", 300, age_h=5 - now_h, holders_chg=50)            # buy share 60%
    good["audit"]["topHoldersPercentage"] = 20
    risky = rec("R", "RISK", 300, age_h=5 - now_h, holders_chg=50)
    risky["audit"]["mintAuthorityDisabled"] = False
    weak = rec("W", "WEAK", 300, age_h=5 - now_h, buy=40_000, sell=60_000, holders_chg=50)
    wash = rec("X", "WASH", 300, age_h=5 - now_h, buy=95_000, sell=5_000, holders_chg=50)   # 95% buys
    fake = rec("F", "FAKE", 300, age_h=5 - now_h, holders_chg=50, mcap=5e8)                  # 5000x liquidity
    db, jup, msgs = _SnipeDB(), _SnipeJup([good, risky, weak, wash, fake]), []

    async def notify(t):
        msgs.append(t)
    sn = LaunchSniper(db, jup, _State(), settings, notify)
    jup.price = 0.01                 # Price V3 agrees with the list price
    assert await sn.scan() == ["GOOD"] and db.opened == ["G"]
    entry = (await sn.positions())["G"]["entry"]
    jup.price = entry * 2            # +100%: peak rises (after two polls), trailing stop follows
    assert await sn.manage() == 0
    assert await sn.manage() == 0
    jup.price = entry * 2 * 0.79     # 21% below the peak -> sell everything (two polls below)
    assert await sn.manage() == 0
    assert await sn.manage() == 1
    mint, ret, reason = db.closed[0]
    assert mint == "G" and reason == "وقف متحرك" and 0.5 < ret < 0.6
    assert "قنص الإطلاقات" in await sn.summary_text()


async def test_sniper_loss_without_rise_is_a_stop_loss():
    import time
    from src.analysis.launches import LaunchSniper
    now_h = (time.time() - NOW) / 3600
    good = rec("G", "GOOD", 300, age_h=5 - now_h, holders_chg=50)
    db, jup = _SnipeDB(), _SnipeJup([good])
    sn = LaunchSniper(db, jup, _State(), settings)
    jup.price = 0.01
    await sn.scan()
    entry = (await sn.positions())["G"]["entry"]
    jup.price = entry * 0.75
    assert await sn.manage() == 0 and await sn.manage() == 1 and db.closed[0][2] == "وقف خسارة"


def test_format_launches_is_valid_telegram_html():
    import re
    from src.analysis.launches import format_launches
    txt = format_launches([], {}, 0)
    # Telegram HTML rejects a bare "<" that does not open a known tag
    assert not re.search(r"<(?!/?(b|i|code|a)\b)", txt)


async def test_sniper_ignores_a_single_spike_tick():
    import time
    from src.analysis.launches import LaunchSniper
    now_h = (time.time() - NOW) / 3600
    good = rec("G", "GOOD", 300, age_h=5 - now_h, holders_chg=50)
    db, jup = _SnipeDB(), _SnipeJup([good])
    sn = LaunchSniper(db, jup, _State(), settings)
    jup.price = 0.01
    await sn.scan()
    entry = (await sn.positions())["G"]["entry"]
    jup.price = entry * 1.05
    await sn.manage()
    jup.price = entry * 2.7          # one odd tick
    await sn.manage()
    jup.price = entry * 1.0          # back to normal: no "trailing" sale from a fake peak
    assert await sn.manage() == 0 and await sn.manage() == 0
    assert (await sn.positions())["G"]["peak"] < entry * 1.1 and not db.closed


async def test_sniper_skips_when_price_v3_disagrees_with_the_list():
    import time
    from src.analysis.launches import LaunchSniper
    now_h = (time.time() - NOW) / 3600
    good = rec("G", "GOOD", 300, age_h=5 - now_h, holders_chg=50)     # list price 0.01
    db, jup = _SnipeDB(), _SnipeJup([good])
    sn = LaunchSniper(db, jup, _State(), settings)
    jup.price = 0.01 * 3e-5          # Fatcoin 12-13: real price far below the list record
    assert await sn.scan() == [] and not db.opened
    jup.price = None                 # no Price V3 price -> no buy
    assert await sn.scan() == [] and not db.opened
    jup.price = 0.0105
    assert await sn.scan() == ["GOOD"]
    assert abs((await sn.positions())["G"]["entry"] / (0.0105 * (1 + settings.SNIPE_SLIP)) - 1) < 1e-9
