from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All runtime settings. Values come from Railway variables (or a local .env)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # --- Infrastructure ---
    PORT: int = 8080
    LOG_LEVEL: str = "INFO"
    REDIS_URL: str
    DATABASE_URL: str | None = None

    # --- Telegram ---
    TELEGRAM_BOT_TOKEN: str
    ALLOWED_ADMIN_CHAT_ID: int

    # --- Data providers ---
    SOLANA_RPC_URL: str | None = None          # Helius mainnet RPC URL
    HELIUS_API_KEY: str | None = None          # used for whale webhooks (next phase)
    BIRDEYE_API_KEY: str | None = None         # optional: holder concentration
    JUPITER_API_KEY: str | None = None         # live prices (and execution later)
    COINGECKO_DEMO_API_KEY: str | None = None  # optional: higher GeckoTerminal limits
    COINGECKO_PRO_API_KEY: str | None = None   # paid plan (Basic: 100k calls/month, 300/min); wins over demo
    GECKO_CALLS_PER_MIN: int = 8

    # --- Execution (live mode is NOT implemented yet; kept for the next phase) ---
    WALLET_PRIVATE_KEY: str | None = None
    TRADING_MODE: Literal["paper", "live"] = "paper"   # informational; live is switched with /live on

    # --- Live trading safety (runs side by side with paper) ---
    LIVE_POSITION_USD: float = 10.0
    LIVE_MAX_OPEN_POSITIONS: int = 5
    LIVE_DAILY_LOSS_USD: float = 15.0
    LIVE_SOL_RESERVE: float = 0.05           # never spend below this (fees + temporary rent)
    LIVE_EXIT_SLIPPAGE_BPS: int = 1000       # stops must get out even in a fast market
    LIVE_MIN_PAPER_TRADES: int = 15          # gate before /live on (override: /live force)

    # --- Optional AI ---
    XAI_API_KEY: str | None = None
    ENABLE_GROK_AUDIT: bool = False

    # --- Risk ---
    MAX_POSITION_USD: float = 20.0
    MAX_OPEN_POSITIONS: int = 5
    DAILY_LOSS_LIMIT_USD: float = 50.0
    MAX_SLIPPAGE_BPS: int = 300
    # live execution cost control (12-15): the live edge is ~1-2%/trade and live costs were 2-4%.
    # Real buys are skipped when Jupiter's quote costs > 1% (thin/fee-heavy route) or when the
    # price is already > 3.5% above the bounce low (fast bounce; the back-test fills at ~2.7%).
    LIVE_MAX_BUY_IMPACT_PCT: float = 1.0
    LIVE_MAX_CHASE_PCT: float = 3.5
    PAPER_START_BALANCE_USD: float = 1000.0
    PAPER_NOTIFY: bool = False              # paper trade messages while live is on (False = silent)
    STOP_COOLDOWN_HOURS: float = 12.0
    LIQUIDITY_BAN_HOURS: float = 72.0
    REST_AFTER_LOSS: bool = False       # 2026-11-24: rests/bans after losses cost ~19% of back-test profit
                                        # (A and B) and made live diverge from the back-test; off.
                                        # Liquidity-collapse bans stay. True restores the old rules.
    STRIKE_LIMIT: int = 2               # stop-losses on one coin within 7 days…
    STRIKE_BAN_HOURS: float = 72.0
    STRIKE_LONG_LIMIT: int = 3          # 3+ stop-losses within 7 days ...
    STRIKE_LONG_BAN_HOURS: float = 168.0  # ... a whole week (mihao: 3 stops, -5.34$ live)      # …ban it this long (its waves are breaking)   # coins whose liquidity collapsed are ignored this long
    MIN_BT_TRADES: int = 2              # no watchlist entry without back-test evidence
    BT_ACCEPT_MEDIAN: bool = True       # ... and the median back-test trade must be positive

    # --- Network costs (Solana) ---
    # Conservative per-transaction cost: base fee (5,000 lamports/signature) + priority fee.
    # A normal swap's priority fee is ~0.00001-0.00002 SOL; 0.0001 leaves room for congestion.
    # A round trip is 3 transactions (buy, sell half, sell rest). The token-account rent
    # (~0.002 SOL) is refunded when the account is closed after the final sell.
    TX_FEE_SOL: float = 0.0001
    SOL_USD_FALLBACK: float = 150.0

    # --- Scanner (which coins qualify) ---
    SCAN_INTERVAL_MIN: int = 120    # 240 until 2026-12-01: more scans -> more coins with >= 25% waves
    SCAN_POOL_PAGES: int = 5
    DISCOVERY_INTERVALS: str = "24h,6h,1h,5m"   # Jupiter top-list windows (no CoinGecko quota)
    # + GeckoTerminal trending, top-volume and most-traded pools (20 per page). 2026-12-01: 10 pages
    # + per-DEX lists brought 816 coins instead of ~520 but the same ~42 passed the filters (the
    # extra ones were mostly "suspicious"), so back to 3 pages and no DEX lists (saves ~10k calls).
    GECKO_DISCOVERY_PAGES: int = 3
    GECKO_DISCOVERY_DEXES: str = ""   # e.g. "pumpswap,raydium,meteora,orca" to add top pools per DEX
    GECKO_DEX_PAGES: int = 3
    MIN_TOKEN_AGE_DAYS: float = 7.0
    MIN_LIQUIDITY_USD: float = 75_000
    # experiment: coins with liquidity between this and MIN_LIQUIDITY_USD are traded on PAPER
    # only (same safety filters), to learn whether smaller coins are worth trading for real
    PAPER_ONLY_MIN_LIQUIDITY_USD: float = 0   # experiment ended 2026-11-21 (3 trades, -8.38$, dumps through the stop); 20_000 re-enables
    PAPER_ONLY_MAX_OPEN: int = 4
    PAPER_ONLY_WATCH_SIZE: int = 10
    MIN_VOLUME_24H_USD: float = 50_000   # was 100k; liquidity >= 50k$ and all safety filters unchanged
    MAX_FDV_USD: float = 300_000_000
    MAX_TOP10_HOLDER_PCT: float = 0.40   # Jupiter audit.topHoldersPercentage
    MIN_ORGANIC_SCORE: float = 20.0       # Jupiter organic score (filters wash trading)
    MIN_HOLDERS: int = 500
    MAX_ANALYZE_PER_SCAN: int = 35
    WATCHLIST_SIZE: int = 15
    MIN_SCORE: float = 55.0
    HISTORY_HOURS: int = 720  # 30 days of hourly candles

    # --- Wave model ---
    ZIGZAG_PCT: float = 0.10
    ENTRY_DROP_FACTOR: float = 0.85   # enter after 85% of the coin's median drop
    TP1_FACTOR: float = 0.60          # first target = 60% of median rise
    TP2_FACTOR: float = 0.85          # second target = 85% of median rise
    MIN_REWARD_RISK: float = 1.3

    # --- Reporting ---
    DAILY_REPORT_HOUR_UTC: int = 5   # 09:00 Muscat

    # --- Monitor ---
    PRICE_POLL_SEC: int = 15          # full watchlist refresh
    FAST_POLL_SEC: float = 2.0        # open positions + coins in the buy zone
    JUPITER_RPM: int = 55             # account budget per 60s (free plan = 60); 600 on Developer
    JUPITER_SCAN_RESERVE: int = 15    # slots per minute scans may never use (monitor at 2s needs ~30)
    BOUNCE_CONFIRM_PCT: float = 0.02  # buy only after a 2% bounce off the local low
    # realistic back-test (coin selection + optimiser): model the bounce entry, the measured
    # polling delay, and count candle wicks only against us (they rarely show in Jupiter's price)
    BT_REALISTIC: bool = True
    BT_ENTRY_SLIP: float = 0.007
    # Entries decided only at the hourly close from the same pool candle as the back-test
    # (live == back-test by construction). The shadow refresh runs ENTRY_CLOSE_DELAY_MIN after
    # each hour; a signal older than ENTRY_CLOSE_MAX_AGE_MIN or a price more than
    # ENTRY_CLOSE_MAX_GAP above the back-test's fill is skipped.
    ENTRY_ON_CLOSE: bool = False
    # 5-minute candles for the fine back-test (research): pools with hourly data in the last
    # FINE_ACTIVE_HOURS, backfilled FINE_BACKFILL_PAGES x 1000 bars (~3.5 days each), then
    # topped up every hour; one GeckoTerminal call every FINE_CALL_GAP_SEC (shared budget).
    # Order flow / holders / smart wallets (research 2026-11-28, no effect on trading)
    FLOW_COLLECT: bool = True
    FLOW_EVERY_MIN: float = 10.0
    FLOW_MAX_POOLS: int = 12          # watchlist + held first, then the most liquid active pools
    HOLDERS_EVERY_MIN: float = 15.0
    BIRDEYE_SMART: bool = True        # top traders of our coins (needs BIRDEYE_API_KEY)
    BIRDEYE_DAILY_COINS: int = 25     # free plan: 30k CU / month
    BIRDEYE_SECURITY: bool = False    # keep the free CU budget for top traders
    # GeckoTerminal research loops (pool trades, 5-minute candles) run only on a paid CoinGecko
    # key: the demo plan's 10k calls/month barely cover candles + shadow + discovery (~6k).
    # Budget on Basic (100k): core ~6k + 5-min top-up every FINE_EVERY_MIN (~15k) + trades for
    # FLOW_MAX_POOLS every FLOW_EVERY_MIN (~52k) = ~73k/month.
    FINE_EVERY_MIN: float = 180.0
    # New-launch tracker (research only): discovery every LAUNCH_EVERY_MIN (4 Jupiter calls),
    # prices of launches seen in the last LAUNCH_TRACK_DAYS every LAUNCH_PRICE_EVERY_MIN (low priority)
    LAUNCH_TRACK: bool = True
    LAUNCH_EVERY_MIN: float = 15.0
    LAUNCH_PRICE_EVERY_MIN: float = 5.0
    LAUNCH_TRACK_DAYS: float = 3.0
    # Paper-only sniping of new launches (research, separate table snipe_trades)
    SNIPE_PAPER: bool = False          # stopped 2026-12-18 (Abdullah OK): launch back-test negative everywhere
    SNIPE_SCAN_SEC: float = 120.0
    SNIPE_POLL_SEC: float = 10.0
    SNIPE_MAX_OPEN: int = 5
    SNIPE_MIN_BUY_SHARE: float = 0.55
    SNIPE_MAX_BUY_SHARE: float = 0.85  # higher = almost surely bots / wash trading
    SNIPE_MAX_MCAP_LIQ: float = 100.0  # market cap above 100x liquidity = unreal valuation
    SNIPE_MAX_TOP10: float = 35.0      # % held by the top 10 holders
    SNIPE_STOP: float = 0.25           # initial stop below entry
    SNIPE_TRAIL: float = 0.20          # sell everything this far below the peak
    SNIPE_MAX_HOURS: float = 24.0
    SNIPE_SLIP: float = 0.02           # per side (thin new pools)
    FINE_COLLECT: bool = True
    FINE_ACTIVE_HOURS: float = 48.0
    FINE_MAX_POOLS: int = 150
    FINE_BACKFILL_PAGES: int = 4
    FINE_CALL_GAP_SEC: float = 4.0
    ENTRY_CLOSE_DELAY_MIN: float = 3.0
    ENTRY_CLOSE_MAX_AGE_MIN: float = 20.0
    ENTRY_CLOSE_MAX_GAP: float = 0.03
    KNOWN_COINS_RECHECK: bool = True
    MAX_DROP_48H: float = 0.40            # no entry when the price is > 40% below its close 48 h ago (12-07)
    SCAN_MARKET_MOVERS: bool = True
    # research (12-10): store candles of coins rejected only for 30-50k$ liquidity or concentrated
    # holders, to back-test them later; they are never watched or traded
    RESEARCH_COLLECT: bool = True
    RESEARCH_MIN_LIQUIDITY_USD: float = 30_000
    RESEARCH_MAX_PER_SCAN: int = 20       # daily-report risers (>= 7 days old) join the scan
    # strategy health: live entries only while the realistic back-test across ALL stored coins
    # averaged more than HEALTH_MIN_PCT per trade over the last HEALTH_WINDOW_DAYS (lagged so
    # those trades are closed). Paper keeps trading regardless, to keep measuring.
    SHADOW_GATE: bool = True          # trade only what the back-test would trade, at its levels
    SHADOW_EVERY_MIN: float = 60.0
    SHADOW_MAX_AGE_MIN: float = 150.0 # older verdict = unknown = no new entries
    HEALTH_GATE: bool = True
    HEALTH_MIN_PCT: float = 0.5      # hard floor for any live entry (= autopilot stop level)
    HEALTH_WINDOW_DAYS: float = 4.0
    HEALTH_LAG_DAYS: float = 2.0
    HEALTH_MIN_TRADES: int = 10
    HEALTH_MAX_AGE_H: float = 12.0   # older reading = unknown = live blocked
    # autopilot (/live auto): the bot switches real trading on and off by itself
    AUTO_START_HEALTH: float = 2.0       # start: health above this ...
    AUTO_START_PAPER_N: int = 10         # ... and the last N paper closes (normal coins) ...
    AUTO_START_PAPER_AVG: float = 0.0    # ... average above this (%)
    AUTO_STOP_HEALTH: float = 0.5        # stop: health at or below this, or
    AUTO_STOP_PAPER_N: int = 8           # the last N paper closes average below 0%
    AUTO_KILL_USD: float = 15.0          # live drawdown from its peak since /live auto: hard stop
    AUTO_MIN_SWITCH_H: float = 12.0      # no restart within this many hours of the last switch
    AUTO_PAPER_SINCE: str = "2026-11-19T06:15:00+00:00"   # shadow back-test gate went live (trades OPENED after)  # re-check every coin with stored history on each scan
    LIQUIDITY_DROP_EXIT_PCT: float = 0.40
    LIQUIDITY_CONFIRM_READS: int = 3       # a drop must persist this many readings…
    LIQUIDITY_CONFIRM_SEC: float = 20.0    # …spanning at least this long (filters data blips)
    LIQUIDITY_ENTRY_BLOCK_MIN: float = 60.0  # no new entry for this long after ANY big drop reading

    @property
    def max_slippage(self) -> float:
        return self.MAX_SLIPPAGE_BPS / 10_000


settings = Settings()
