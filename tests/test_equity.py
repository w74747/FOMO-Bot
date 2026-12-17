import fakeredis.aioredis

from src.core.state import StateManager
from src.trading import equity as eqm


class Wallet:
    async def sol_balance(self):
        return 2 * 10 ** 9          # 2 SOL


class Live:
    sol_usd = 100.0
    wallet = Wallet()


class Jup:
    def __init__(self):
        self.asked = []

    async def prices(self, mints):
        self.asked += mints
        return {m: {"price": 0.5} for m in mints}


def state():
    return StateManager(client=fakeredis.aioredis.FakeRedis(decode_responses=True))


async def test_equity_counts_sol_and_open_tokens():
    st, jup = state(), Jup()
    await st.save_position("M", {"mint": "M", "remaining_qty": 30 * 10 ** 6, "decimals": 6,
                                 "entry_price": 0.4}, "live")
    eq = await eqm.live_equity(st, Live(), jup)
    assert eq["sol"] == 2 and abs(eq["tokens_usd"] - 15) < 1e-9 and abs(eq["total"] - 215) < 1e-9
    assert jup.asked == ["M"]
    assert "215.00$" in eqm.line(eq)
    assert await eqm.live_equity(st, None, jup) is None


async def test_history_and_24h_change():
    st = state()
    t0 = 1_000_000.0
    assert await eqm.record(st, 200, now=t0)
    assert not await eqm.record(st, 201, now=t0 + 600)          # too soon
    assert await eqm.record(st, 205, now=t0 + 3600)
    ch = await eqm.change(st, 210, hours=24, now=t0 + 86400)
    assert ch["old"] == 200 and abs(ch["pct"] - 5) < 1e-9 and ch["usd"] == 10
    assert await eqm.change(st, 210, hours=24, now=t0 + 2 * 86400) is None   # no snapshot near
    await eqm.record(st, 1, now=t0 + 9 * 86400)                              # prunes old ones
    assert len(await eqm.load_hist(st)) == 1


async def test_report_shows_total_and_change(monkeypatch):
    from src.bot import report
    st = state()
    await eqm.record(st, 200, now=__import__("time").time() - 86400)

    async def eq():
        return {"total": 190.0, "sol": 1.9, "sol_usd": 100.0, "tokens_usd": 0.0, "n": 0}
    lines = await report._equity_lines(st, eq, 24)
    txt = "\n".join(lines)
    assert "190.00$" in txt and "-10.00$" in txt and "-5.00%" in txt


def test_fees_lines():
    from src.bot.report import _fees_lines
    assert "لا صفقات" in _fees_lines([], [{"mode": "live"}], 24)[0]
    rows = [{"mode": "live", "fees_usd": 0.3, "volume_usd": 20.0},
            {"mode": "live", "fees_usd": 0.1, "volume_usd": 20.0},
            {"mode": "live"}]                                   # before 12-18: no data
    txt = "\n".join(_fees_lines(rows[:1], rows, 24))
    assert "0.30$ على 1 صفقة" in txt and "0.40$ على 2 صفقة = 1.00%" in txt
