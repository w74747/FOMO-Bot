import time
from datetime import datetime, timedelta, timezone

import fakeredis.aioredis

from src.analysis.market import MarketReporter, extract, format_movers, format_opportunities, pick_movers, reasons
from src.config import settings
from src.core.state import StateManager

NOW = 1_800_000_000


def rec(mint, sym, chg, liq=100_000, age_h=48, buy=60_000, sell=40_000, holders_chg=0.0, **kw):
    created = datetime.fromtimestamp(NOW - age_h * 3600, tz=timezone.utc).isoformat()
    r = {"id": mint, "symbol": sym, "name": sym, "usdPrice": 0.01, "liquidity": liq, "mcap": 1e6,
         "holderCount": 1000, "organicScore": 50, "firstPool": {"createdAt": created},
         "audit": {"mintAuthorityDisabled": True, "freezeAuthorityDisabled": True, "topHoldersPercentage": 20},
         "stats24h": {"priceChange": chg, "buyVolume": buy, "sellVolume": sell, "numBuys": 100, "numSells": 80,
                      "numTraders": 150, "holderChange": holders_chg, "buyOrganicVolume": buy, "sellOrganicVolume": sell},
         "stats6h": {"priceChange": chg / 2}, "stats1h": {"priceChange": 1}}
    r.update(kw)
    return r


def test_extract_and_reasons():
    m = extract(rec("M", "NEW", 300, age_h=5, holders_chg=40, ctLikes=80, smartCtLikes=3,
                    graduatedAt=datetime.fromtimestamp(NOW - 3600, tz=timezone.utc).isoformat(), launchpad="pump.fun"),
                NOW)
    assert abs(m["age_days"] - 5 / 24) < 1e-6 and m["buy_share"] == 0.6
    r = reasons(m, NOW)
    assert any("عملة جديدة" in x for x in r) and any("pump.fun" in x for x in r)
    assert any("ضغط شراء" in x for x in r) and any("الملاك" in x for x in r) and any("X" in x for x in r)
    old = extract(rec("O", "OLD", 80, age_h=24 * 30, buy=50_000, sell=50_000), NOW)
    assert any("قديمة" in x for x in reasons(old, NOW))
    calm = extract(rec("C", "CALM", 5, buy=50_000, sell=50_000), NOW)
    assert "لا مؤشر" in reasons(calm, NOW)[0]


def test_pick_movers_filters_sorts_dedupes():
    recs = [rec("A", "AAA", 50), rec("B", "BBB", 200), rec("B", "BBB", 200), rec("L", "LOW", 900, liq=5_000),
            rec("U", "USDC", 999), rec("C", "CCC", 120)]
    ms = pick_movers(recs, 20, NOW)
    assert [m["symbol"] for m in ms] == ["BBB", "CCC", "AAA"]


class _Jup:
    def __init__(self, recs):
        self.recs = recs

    async def top_tokens_raw(self, cat, iv, limit):
        return self.recs

    async def token_info_raw(self, mints):
        return [r for r in self.recs if r["id"] in mints]


class _DB:
    def __init__(self):
        self.movers = self.opps = None

    async def trades_since(self, since):
        return [{"mint": "A", "side": "BUY", "mode": "paper"}, {"mint": "A", "side": "SELL", "mode": "paper", "pnl_usd": 2.5}]

    async def analyses_since(self, since):
        now = datetime.now(timezone.utc)
        return [{"mint": "W", "symbol": "WAV", "score": 80, "stats": {"reasons": [], "n_cycles": 50, "median_drop": 0.2,
                 "median_rise": 0.25, "avg_cycle_hours": 8}, "backtest": {"trades": 5, "total_return_pct": 30},
                 "plan": {"entry": 1}, "scanned_at": now - timedelta(hours=2)},
                {"mint": "B", "symbol": "BBB", "score": 40, "stats": {"reasons": ["trend down"]}, "backtest": {},
                 "plan": None, "scanned_at": now - timedelta(hours=3)}]

    async def jup_min_since(self, mint, since_ts):
        return 0.02                               # WAV never dipped to its entry level (1.0 * 0.01)

    async def jup_series(self, mint, since_ts):
        return [(since_ts + 60 * k, 0.02) for k in range(10)]   # flat: never dips to the level

    async def save_movers(self, day, movers):
        self.movers = movers

    async def save_opportunities(self, day, opps):
        self.opps = opps


async def test_market_reporter_run():
    recs = [rec("A", "AAA", 150), rec("B", "BBB", 200), rec("W", "WAV", 10), rec("Y", "YNG", 90, age_h=1)]
    state = StateManager(client=fakeredis.aioredis.FakeRedis(decode_responses=True))
    await state.set_watch_item("W", {"pool": "P", "symbol": "WAV", "entry": 0.008, "stop": 0.006})
    db = _DB()
    mr = MarketReporter(db, _Jup(recs), state, settings)
    movers_txt, opps_txt = await mr.run()
    st = {m["symbol"]: m["bot_status"] for m in db.movers}
    assert "تداولها: 1 صفقة · +2.50$" in st["AAA"] and "رفضها" in st["BBB"] and "قائمة المراقبة" in st["WAV"]
    assert "استبعدها المسح" in st["YNG"]           # 1 hour old: too young
    assert [o["symbol"] for o in db.opps] == ["WAV"] and db.opps[0]["in_movers"]
    assert "أعلى 4 عملة" in movers_txt and "فرص البوت" in opps_txt
    assert "لم يهبط لمستوى الشراء" in st["WAV"]
    assert "سوقنا" in movers_txt and "عضوي" in movers_txt
    flags = {m["symbol"]: (m["in_top20"], m["in_old10"]) for m in db.movers}
    assert flags["YNG"] == (True, False) and flags["AAA"] == (True, False)   # 48 h old: not in the 7-day list
    assert format_opportunities([], {"traded": 0, "pnl": 0, "in_movers": 0, "avg_chg": 0})
    assert format_movers([], {"young": 0, "lt7": 0, "old": 0, "watched": 0, "traded": 0})
    assert time.time()



async def test_why_not_uses_the_level_in_force_at_the_time():
    from src.analysis.market import MarketReporter

    class DB:
        def __init__(self, prices):
            self.p = prices

        async def jup_series(self, mint, since_ts):
            return [(since_ts + 60 * k, px) for k, px in enumerate(self.p)]
    item = {"entry": 0.7, "stop": 0.6, "ref_high": 1.0, "shadow": {"ok": True, "why": ""}}
    # rose 1.0 -> 1.5 with shallow 10% dips: today's level 0.7*1.5=1.05 is above the old lows,
    # but the level at each moment was never reached
    rep = MarketReporter(DB([1.0, 0.9, 1.2, 1.08, 1.5]), None, None, None)
    assert "تراجعاته أصغر" in await rep._why_not("X", item)
    rep = MarketReporter(DB([1.0, 0.69, 0.75]), None, None, None)
    assert "الارتداد" in await rep._why_not("X", item)
    rep = MarketReporter(DB([1.0, 0.69, 0.4]), None, None, None)
    assert "الوقف" in await rep._why_not("X", item)
