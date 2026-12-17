# FOMO-Bot — CLAUDE.md

## What this is
Solana memecoin "wave" trading bot. Finds coins older than 7 days that repeat ~20-30% drops
and rebounds, learns each coin's median drop/rise from hourly candles, and trades the waves:
buy after the typical drop + a 2% bounce, sell half at TP1, trail the rest. Paper and live
books side by side; live is controlled by an autopilot. Owner: Abdullah (Oman, Asia/Muscat).
Always reply to him in Arabic unless he writes in English. Telegram texts are Arabic.

## Stack
- Python 3.11, asyncio. python-telegram-bot 21.6 (polling, HTML, admin chat filter),
  aiohttp, redis.asyncio (state, prefix "fb:"), asyncpg (Postgres), pydantic-settings,
  loguru, solders 0.23.0.
- Railway: service FOMO-Bot + Postgres + Redis. `main` auto-deploys. Health server :8080.
- Data: Jupiter Tokens V2 (discovery), Price V3 (live prices), Swap API V2 (/order ->
  sign -> /execute); GeckoTerminal OHLCV (CoinGecko Demo key); Helius RPC (mint/freeze
  checks, balances). Birdeye disabled.

## Layout
- src/config.py — all settings (env overrides on Railway)
- src/core/state.py (Redis: positions per book "paper"/"live", watchlist, cooldowns,
  strikes, params overrides, health, live flags), src/core/database.py (Postgres tables:
  token_analyses, paper_trades, candles, tracked_pools, closed_positions, jup_prices)
- src/data/: http.py (RateLimiter, PriorityLimiter, retries, key redaction), jupiter.py,
  geckoterminal.py, safety.py, models.py
- src/analysis/: waves.py (zigzag, wave_stats, score), backtest.py (walk-forward,
  realistic options), optimizer.py (grid, A/B split by pool hash), scanner.py (discovery,
  prefilter, candles, watchlist, shadow_refresh, update_health), regime.py (market regime,
  entry/exit models, edge decay, strategy health), reconcile.py, shadow.py
- src/trading/: strategy.py (params, levels, plan, trailing), broker.py (PaperBroker,
  check_risk), live.py (LiveBroker), wallet.py, monitor.py (2 s fast / 15 s full loop),
  autopilot.py (/live auto)
- src/bot/: controller.py (Telegram commands), report.py (daily report), reasons.py
- src/main.py — wires everything; background loops: scanner, monitor, daily report,
  shadow (hourly), autopilot (10 min), Jupiter price recorder (1 min), one-off jobs
  guarded by Redis meta flags.

## Key rules (do not break)
- Live signal = back-test signal (shadow gate). Any change to entry/exit logic must be made
  in BOTH backtest.py and monitor.py, then checked with /reconcile.
- Realistic back-test is the default (BT_REALISTIC): bounce entry + 0.7% delay, candle
  wicks only count against us. Never judge a strategy on the old wick model.
- Optimiser recommends only if >= 10% better on half B and not worse on half A.
- Live safety: health <= +0.5% blocks live entries; autopilot stop rules; kill switch 15 $
  drawdown since /live auto; daily loss limit 15 $; SOL reserve 0.05; exits use 10% slippage
  and never check price impact.
- Jupiter budget: 55 req/min shared (free plan 60); prices/orders high priority.
- Never print, log or commit WALLET_PRIVATE_KEY or API keys (http.redact hides keys).
- Ask Abdullah before destructive Railway actions or before turning live trading on.
- No rest/ban after losses (REST_AFTER_LOSS=False, 2026-11-24): bans cost ~19% of back-test
  profit in both halves and made live diverge from the back-test. A broken wave waits for a
  new high (shadow bt_blocked). Liquidity-collapse bans (72 h) stay.

## Workflow
- Tests: `python -m pytest -q` and `python -m pyflakes src tests` (136 passing as of
  2026-12-01). Check for "FAILED" explicitly before committing.
- Commit to feature/wave-scanner, push it and push it to main (Railway deploys main).
  After deploy, read Railway logs (startup, "strategy health", "shadow:" lines).
- Telegram "Conflict: terminated by other getUpdates" right after a deploy is the old
  instance shutting down — harmless.

## Current state (2026-12-07)
- LIVE BACK ON (Abdullah's decision 2026-12-07 15:21 Muscat, after the 12-07 review; I had advised
  more paper first): one-off live_auto_1207 = /live auto (autopilot on, kill-switch baseline reset
  12-07). Sizes unchanged: LIVE_POSITION_USD 20 (Railway), max 6 open, daily loss 15 $, kill 15 $.
  Same day the 48 h crash filter was applied (approved): MAX_DROP_48H 0.40 -> backtest()
  max_drop_48h (via bt_kwargs: shadow / reconcile / health), shadow "ref48" (hourly close 48 h
  before the current hour), Monitor._crashed_48h blocks the entry with a message. The hourly
  monitor must not turn live off/on by itself beyond the autopilot rules; report to Abdullah.
  First night live (12-07/08): Slingoor -4.91 (paper -4.74), Rings -0.58 (-0.10), Pois -2.97 (-3.07)
  = -8.46$ vs paper -7.91$ on the same trades (gap < 1%/trade; losses = market, not execution).
  Kill switch used 8.46 of 15 $. 2026-12-08 05:05 UTC (Abdullah OK): LIVE_POSITION_USD 20 -> 10
  on Railway (more trades for the same remaining risk); paper stays 20 $.

- 12-10 (Abdullah asked): src/analysis/replay.py replay_coin = hourly shadow verdict + monitor rules
  replayed on 1-min jup_prices (why did watched coins like Rings rise without a buy?); market.py
  _why_not compares the 24 h low with TODAY's entry (it moves up with new highs) -> misleading.
  variants.run_variant wave_band=(enter, exit) + band_models: fixed 25% vs a band (Abdullah: "20~26%
  instead of a fixed cut"), A/B/early/late with the crash filter. One-off replay_v1/v2.
  RESULTS 12-10: replay (72 h) matches the bot's real buys on every coin (STANK 3/3, Pois 2/2,
  Slingoor 2/2, Rings 1/1) -> no monitor bug. Rings rose +97% with pullbacks smaller than its usual
  30% drop (closest -0.5% above the level in force) -> correctly not bought; the report label
  was wrong -> _why_not now walks 1-min prices against the running level (jup_series).
  Bands (111 pools, A / B / before 26-11 / after): fixed 25% +0.73% (+1.47/-0.10/+1.22/+0.19) is
  best; fixed 24% -0.30, 22% -0.44, 20% -1.34; band 25/23 +0.06, 25/22 +0.11, 25/20 +0.04,
  26/22 +0.64 -> keep the fixed 25% gate (PINO-type misses are the price of it).

- RESEARCH COINS (Abdullah OK 2026-12-10, data only, never watched/traded): scanner.research_tokens =
  coins rejected ONLY for liquidity 30-50k$ (RESEARCH_MIN_LIQUIDITY_USD) or ONLY for top-10 holders
  > MAX_TOP10_HOLDER_PCT; Scanner.collect_research stores their hourly candles each scan (<= 20,
  mint check first) and registers them in Redis meta "research_pools" {pool: mint, symbol, why, liq,
  top10, ts}; fine_loop then adds 5-min candles. Controller._fine_datasets(research="exclude"|"only"|
  "all") keeps the usual studies on tradeable coins. Test after ~2 weeks (~12-24) on the 5-min model.
  Gecko: ~+10-15k calls/month.

- LAUNCH BACK-TEST (launchtest_v1, 2026-12-14 20:09 UTC; Abdullah asked for a way to double the
  balance): src/analysis/launchtest.py on 152 recorded launches (14 days, 5-min Jupiter prices,
  entry at first sight). EVERY rule set negative in A, B, early and late: at 3% cost/side best
  -12.5%/trade (safety + age >= 6 h, stop/trail 15%), current sniper exits -19%/trade, all launches
  win rate ~22-28%, only ~3% of trades doubled; at 6% cost -18..-25%. The paper sniper's +11.47$
  (8 trades) was luck. Conclusion given to Abdullah: no evidence-based way to double; do not snipe
  live. Live so far since 12-07: 17 trades +1.00$; old live 19 trades -19.37$.

- LIVE EXECUTION CAPS (2026-12-15, Abdullah: "take the wheel, do the most you can"): live buys
  skipped when Jupiter's quote costs > LIVE_MAX_BUY_IMPACT_PCT 1% (was the 3% slippage cap; STANK
  quoted 1.3-3.4%) or the price is > LIVE_MAX_CHASE_PCT 3.5% above the bounce low (back-test fills at
  ~2.7%; live averaged 2.7-2.8%, fast bounces 4-5%). Paper unchanged (measures what the caps skip).
  Plan given: cut execution cost first; size back to 20$ only after ~10 live trades with a live-vs-
  paper gap < 1%/trade; research coins 12-24; flow/smart re-test with 3 weeks of data.

- 12-16 STATUS: live since 12-07 = 18 closed +4.36$ (LOOKSMAX 12-15 live +3.36$ on 10$ vs paper
  +5.85$ on 20$ -> live better than scaled paper); LEAN live open. Caps so far: blocked LOOKSMAX
  18:07 (paper -4.13) and DREGG (paper +3.08). Sniper paper keeps losing (BITCAT -13%, ODALL -27%).
  signals_v2 (110 pools, 268 trades, crash filter now in the baseline): current +1.44%/trade
  (A +0.40 / B +2.54 / before 27-11 +1.84 / after +1.07) = first time positive in all four splits.
  Flow "net buy > 0 in the 15 min before entry": +2.45% (15 tr: A +3.23 / B +1.77) vs same trades
  -2.78% -> promising, too few (only ~34 covered trades); 60-min flow, smart-wallet buys, holders,
  market >= 0 and lower-low do not help. Re-test flow-15m with the research coins on 12-24.

- 12-18 (Abdullah asked): src/trading/equity.py: total real balance (wallet SOL x SOL price + open live
  positions at Jupiter prices) shown on every live buy/sell message (paper messages show the paper
  balance); hourly snapshots in Redis meta "equity_hist" (8 days); daily report and /report show the total
  and the change vs ~24 h ago ($ and %; includes SOL price moves and any deposit/withdrawal). Commit 593d59d.
  Live since 12-07: 20 closed +4.95$ (LEAN -1.13, DREGG +1.72 vs paper +4.26 on 20$). Health ~+10.7%.
  Same night (Abdullah "نعم قم بذلك"): paper sniper STOPPED (SNIPE_PAPER=False; launches report no longer
  shows it); one-off fatcoin_del_v1 deletes the fake Fatcoin -100% row from snipe_trades; live positions now
  record fees_usd (paid above the signal price: network + priority fees, slippage, impact; rent excluded;
  unclamped) and volume_usd -> closed_positions columns; daily report shows real fees 24 h / since 12-18.

## State 2026-11-27 .. 12-07 (history)
- PAPER ONLY until Abdullah decides (his call 2026-11-27): the lower-lows gate was dropped and
  the bot runs paper only for 3 days (to 2026-11-30) to watch the results. One-off
  paper_only_1127 disabled the autopilot and set live off. The monitor must NOT re-enable
  /live auto or live; on 2026-11-30 review the paper trades since the deploy (avg, vs back-test
  via /reconcile) and give Abdullah a recommendation. Re-enabling /live auto resets the kill
  switch baseline (auto_since).
  11-30 REVIEW SENT (hourly monitor, 2026-11-30 03:25 UTC; do not resend): paper since the
  11-27 deploy (from logs): 13 closed trades, +12.61$ total, avg +0.97$ (~+4.9%/trade on 20$),
  median +0.07$ (~0%), 7 win / 6 loss; profit comes from 3 trades (Rings +7.73, BRUH +6.22,
  paws +4.88), most others time stops near 0. Open: JOB, FLOAT, mihao. Recommendation: stay
  paper only (13 trades too few; finetest 5-min close ~+0.2%, rule "clearly positive on A and
  B" not met); Abdullah to re-run /finetest and /reconcile and decide.
- Wave-size gate RAISED 2026-12-01: score() rejects median drop < 25% (see ENTRY FILTERS).
- Lower-lows gate REMOVED 2026-11-27 from score() in waves.py (no rejection; it still lowers the
  score). Downtrend gate kept. Entry desync (Jupiter price vs pool candles) is still open.

- ENTRY-MODE FINDING 2026-11-27 (entrymode_v1, 258 pools): the same strategy entered at the
  hourly CLOSE (ENTRY_ON_CLOSE, which live can reproduce exactly) loses: 511 trades, avg -2.53%,
  median -6.0%, A -675% / B -618% (bounce 1% and 3% also negative), vs the current intra-hour
  model +6.22% avg (A +2336 / B +2301). The current model only buys bounces that held until the
  candle close (lookahead), live at 2 s cannot know that -> its edge is likely overstated, which
  fits the real results (live ~-5%/trade, paper negative after the first 10). ENTRY_ON_CLOSE stays
  False (code kept: backtest close_entry, shadow signal, Monitor.enter_signals). The lower-lows
  gate result was measured on the same optimistic model. Proposed next: back-test entries/exits
  on 5-minute candles (stats from hourly) + jup_prices to measure the edge live can capture,
  before any return to live.
- 5-MINUTE TEST (approved by Abdullah 2026-11-27, research only): src/analysis/finetest.py
  backtest_fine (brain on hourly: stats/score/levels/refit 24 h; entries + exits on 5-min
  candles; modes "close" = decide at each 5-min close, no lookahead, and "intra" = current
  bounce model inside the 5-min bar). fine_models compares hourly intra / hourly close / 5-min
  intra / 5-min close on the same period per pool, A/B. Data: table candles_5m, filled by
  fine_loop (Scanner.collect_fine: active pools <= 150, backfill 4 x 1000 bars, hourly top-up,
  one Gecko call / 4 s). First full backfill sends the result once (finetest_v1); /finetest
  re-runs it. Abdullah: wait a few days, then judge the paper trades + this test together
  (review 2026-11-30). Live return only if "5-min close" is clearly positive on A and B.
  FIRST RESULT finetest_v1 (2026-11-27 12:44 UTC, 61 pools, ~19.8 days each): hourly intra 166
  trades avg +5.53% (A +3.73 / B +7.65); hourly close 116, avg -0.48% (A -1.34 / B +0.87);
  5-min intra 242, avg +3.05% (A +3.09 / B +3.01); 5-min close 221, avg +0.23%, median -1.9%
  (A -0.13 / B +0.65) -> NOT clearly positive; live-capturable edge ~0. Data still filling
  (62 of <=150 pools); re-run /finetest before the 11-30 review.
  Live (2 s) sits between 5-min close and 5-min intra -> thin edge. Paper 27/11: paws and
  Rings both hit TP1 (+2.77$, +3.51$).
- 5-MIN PARAMETER SEARCH (approved 2026-11-28, research only): finetest.fine_grid, 324 combos
  (bounce 1/2/3/5%, entry_drop 0.8/1.0/1.2, stop_drop 0.5/0.7/1.0, tp1 0.5/0.7/1.0, trail
  0.3/0.4/0.6) on the 5-min close model, ranked by the worse half (>= 25 trades per half).
  One-off finegrid_v1, /finegrid re-runs. Best combos on ~20 days are partly luck: adopt only
  what stays good on later data, with Abdullah's approval, in BOTH backtest + live.
  RESULT finegrid_v1 (2026-11-27 20:42 UTC, 63 pools): current settings 225 trades +0.27%
  (A -0.27 / B +0.90); only 2 of 324 combos positive in both halves, best bounce 3% + trail
  x0.6: +0.43% (A +0.47 / B +0.39), i.e. no parameter set gives a real edge. Conclusion: the
  edge is not in the parameters; the entry idea itself is ~breakeven under honest execution.
  Nothing changed. Live stays off; next steps (new entry signal, wallet tracking, or more data)
  are Abdullah's call.

- FLOW / HOLDERS / SMART WALLETS (approved by Abdullah 2026-11-28, research only, no effect on
  trading): src/analysis/flow.py FlowCollector. flow_loop: GeckoTerminal pool trades (<= 300
  latest, table pool_trades) for watchlist + held + most liquid active pools (<= 20) every 5
  min; Jupiter holderCount (table holders) every 15 min. smart_loop: once a day Birdeye
  top_traders (30 d, total_pnl) of <= 25 of our coins -> table smart_wallets (bots excluded in
  db.smart_wallets). src/data/birdeye.py; needs BIRDEYE_API_KEY on Railway (free Standard plan
  30k CU/month, 1 rps; top_traders may need Starter 99$/month: on 401/403 it stops and
  /wallets says so). BIRDEYE_SECURITY=False keeps the free budget off token_security.
  Commands /flow, /wallets. Abdullah prefers Birdeye over hand-picked FOMO wallets. Plan:
  after ~1 week test flow-gated entries (net buying / smart buys before the bounce) on the
  honest 5-min-close model, A/B, before any use. Watch GeckoTerminal 429s (CoinGecko Demo
  plan is listed as 10k calls/month; no 429 from it seen so far).

- GECKO QUOTA 2026-11-28 08:45 UTC: the CoinGecko Demo key hit its 10,000-call MONTHLY cap
  (error 10006; flow_loop trades + fine_loop used it up). Fix 3fc1a57: a 10006 429 is not retried and
  GeckoClient switches to the keyless api.geckoterminal.com (20/min) until restart; keyless gives
  some 429s at that rate but shadow/candles keep working. Demo quota should reset 2026-12-01.
  Open for Abdullah: slow flow/fine loops until then, or a paid CoinGecko plan.
  2026-11-28 follow-up: keyless still drew constant 429s (core candles/shadow competing with
  research loops) -> while gecko.fallback: KEYLESS_PER_MIN 15, flow trades only watchlist +
  held (<= 8) every 15 min, 5-min candle top-up paused; GeckoClient returns to the demo key by
  itself in a new UTC month (no restart needed). From December the research loops use the
  10k/month quota again and will run out again: budget them (or a paid plan) before Dec 1.
  2026-11-28 14:25 (6249dbc): scans had not finished since 07:41 UTC: on keyless, best_pools made one
  call per token after a failed (429) multi call, each retried 30-180 s. Now no per-token calls on
  keyless or after a failed multi call. Keyless still 429s almost every call from Railway's IP.
- GECKO BUDGET (2026-11-29): research loops that call GeckoTerminal (pool trades, 5-min candle
  top-up) run ONLY with COINGECKO_PRO_API_KEY (pro-api.coingecko.com, header x-cg-pro-api-key;
  GeckoClient.paid). Recommended plan: Basic 35$/month (100k calls, 300/min; Abdullah saw a
  -20% first-month code). Budget: core ~6k + 5-min top-up every 3 h (~15k) + trades for 12
  pools every 10 min (~52k) = ~73k/month. Without it: candles/shadow/discovery only on the demo
  key; holders (Jupiter) and Birdeye smart wallets keep running.

- 11-30 FULL REVIEW (scheduled, sent 2026-11-30 ~11:15 UTC; one-off review1130): paper since
  11-27 11:22 UTC: 15 closed, 7 wins, +10.23$ (avg +3.4%/trade, median -0.25%); without the
  top 3 (Rings +7.73, BRUH +6.22, paws +4.88) -8.6$. 10 of 15 exits were time stops (net -2.92$).
  Reconcile: only ~4 of those 15 were back-test trades (rest: pool candle never reached the
  level / bt saw no bounce) -> entry desync persists (inherent: the honest close-entry version
  loses, so "fixing" it means a new entry signal, not syncing). finetest (68 pools, ~22 days):
  5-min close +0.35%/trade (A -0.28 / B +1.06), unchanged. RECOMMENDATION GIVEN: stay paper,
  do NOT re-enable /live auto; next: flow / smart-wallet entry signals on the 5-min model
  (~2026-12-07, scheduled check-in), plus time-stop length in the 5-min grid.

- DAILY MARKET REPORTS (Abdullah 2026-11-30, research only): src/analysis/market.py
  MarketReporter, daily at DAILY_REPORT_HOUR_UTC:05 (+ one-off market_v1, command /market).
  (1) top 20 risers (24 h) from Jupiter toptrending/toptraded/toporganicscore 24h+6h (raw
  Tokens V2 records via jupiter.top_tokens_raw), liquidity >= 20k$, volume >= 50k$: numbers,
  age, inferred reasons (new/graduated/old revival/volume vs liquidity/buy pressure/holders/
  liquidity/X likes/last-hour spike/low organic) and the bot's status (traded, watched,
  rejected + why, prefiltered + why, not scanned) -> table market_movers (raw record in data).
  (2) bot opportunities: coins the scan accepted in 24 h + watchlist, with wave stats,
  back-test, market numbers, trades/PnL, in top-20 -> table bot_opportunities. Since 11-30
  token_analyses.stats also stores the scan's rejection "reasons".
  v2 (same day, after the first report): organic-share warning removed (it fired on all 20;
  shown as a number until calibrated); extra section "our market" = top 10 risers aged >= 7 days
  (market_movers.in_top20 / in_old10); watched coins that rose without a trade get the reason
  from 1-min jup_prices (never dipped to the entry level / broke the stop / shadow blocked / no
  2% bounce). First report: 6 of the top 8 were < 1 day old pump.fun graduates (+2000..13000%);
  old coins rose +27..51% (one wave); watched Huss +36% and Rings +27% were not bought.
- NEW-LAUNCH TRACKER (Abdullah 2026-11-30: "don't miss the +2000% launches"; research only, no
  trading): src/analysis/launches.py. Every 15 min Jupiter toptrending/toptraded/toporganic 1h
  (+ trending 6h): coins < 2 days old with liquidity >= 20k$ and volume >= 50k$ -> table
  launches (numbers at first sight + raw record); their price every 5 min for 3 days into
  jup_prices (low-priority Jupiter calls). Daily (with /market): launches seen in 24 h and what
  buying at first sight gave after 1 h / 6 h / 24 h (median, mean, share +50% / -50%, 24 h peak,
  count with no price = dead, which makes the numbers look better than reality). After ~2 weeks:
  test simple launch rules (buy pressure, holder growth, graduation age) before any use.

- STRATEGY VARIANTS (Abdullah 2026-11-30 "try things that can give different results"; research
  only): src/analysis/variants.py run_variant on the 5-min close model, A/B: dip entry (current)
  vs BREAKOUT (first 5-min close >= 1% above the prior 24 h high close, last hour excluded);
  exits: current / hour_cut (sell at the first hourly close if its body does not confirm the
  bounce) / time stop x3 / no time stop / "trail" = ride the move and sell everything 8/12/20%
  below the peak (Abdullah's idea). One-off variants_v1, /variants.
  RESULT variants_v1 (2026-11-30 15:42 UTC, 68 pools, ~22 days, per trade A / B): current dip
  +0.33% (-0.42 / +1.20) is the BEST; hour_cut -1.90% (-2.53 / -1.18: cuts winners); time
  stop x3 -0.59%; no time stop -0.75%; dip + sell-all trail 8% -0.88%, 12% -0.89%, 20% -0.19%
  (-1.71 / +1.56); breakout (+TP1/trail) -2.23% (-4.99 / +0.61), breakout trail 8% -2.00%,
  12% -1.79%, 20% -3.78%. None positive in both halves -> nothing adopted. Remaining
  candidates: flow / smart-wallet entry gates (12-07) and launches (tracker + paper sniper).
- /rise (2026-12-01, excursion.py, 89 closed positions): realised avg -1.9% / median -7.1%;
  candle-high peak while held avg +16.4% / median +12.9%; 24 h peak median +14.5%; 84% rose
  >= 5%. Misleading on its own (candle highs incl. wicks, hourly fallback).
  Fixed take-profit test (tpfixed_v1, 72 pools, 5-min close, sell all at target): current
  +0.49% (A -0.01 / B +1.06) still best; TP 5% win 68% but -1.92% (A -1.43 / B -2.52); 8%
  -1.74%; 10% -1.54%; 12% -1.12%; with 10-12% stops worse (-1.95..-2.68%); without time stop
  no better. Losers (~32%) average about -14%, eating the small wins. Abdullah proposed TP 5%
  in paper; NOT applied (recommendation: the edge must come from avoiding the losers = entry
  gates, 12-07).
- /factors (2026-12-01, factors_v1, 287 trades of the current strategy on the 5-min close model;
  wins 125 avg +17.6%, losses 162 avg -12.9%): returns by low / mid / high third, A | B.
  Consistent in both halves: dip depth from the high (thirds at 23% / 27%): A -2.8/-0.2/+2.9,
  B -3.6/+1.3/+4.6 (monotonic); wave size median_drop (24% / 27%): A -3.7/-0.3/+3.1, B
  -0.2/-1.8/+4.4; also flagged but not monotonic / likely noise: short cycles <= 6 h, buying
  00-10 UTC, dip ~= the coin's usual drop. Not consistent: 1 h / 24 h / 7 d price change,
  6 h volume, hours since the high, bounce strength, n_cycles, liquidity. Thresholds were
  picked on the same data -> must be confirmed on newer data before use.

- ENTRY FILTERS (filters_v1, 2026-12-01, 72 pools, 5-min close, A / B / before 23-11 / after):
  none +0.35% (-0.12 / +0.89 / -0.53 / +1.96); dip >= 25% +1.14%; dip >= 27% +2.32% (166 tr);
  dip >= 30% +1.91%; waves (median drop) >= 25% +2.41% (162 tr: +2.03 / +2.86 / +1.04 / +4.81);
  waves >= 27% +3.88% (85 tr); dip 25 + waves 25 +2.16%; 27+27 +3.07%. All positive in all
  four splits; medians still ~0 (profit from big winners). APPLIED (approved by Abdullah,
  paper only): waves.MIN_MEDIAN_DROP = 0.25 in score() (was 8%), so scanner/back-test/shadow/
  live change together; coins like CBUCKS, JOB, mihao, BRUH, CLAUDIA (~20-24% waves) leave the
  watchlist -> fewer trades. Thresholds were picked on this data: judge on paper trades after
  2026-12-01 ~12:30 UTC. After it the watchlist fell to 2 (Huss, Rings) -> Abdullah asked to
  widen discovery (13:45 UTC): GeckoTerminal trending / top-volume / most-transactions pools
  10 pages each + top pools of pumpswap, raydium, raydium-clmm, meteora, meteora-damm-v2, orca
  (3 pages each), pages stop early when short; SCAN_INTERVAL_MIN 240 -> 120. Safety and
  liquidity filters unchanged. Gecko budget: roughly +10k calls/month (watch the quota).
  Result of the first wide scan: 816 coins checked (was ~520; 238 'suspicious') but 42 passed
  the filters (same as before), watchlist still 2 -> reverted (Abdullah OK, 12-01 18:15 UTC):
  GECKO_DISCOVERY_PAGES 3, no DEX lists (code kept: busy_pools stays, GECKO_DISCOVERY_DEXES
  empty). Scans stay every 120 min. Conclusion: few safe, liquid coins with >= 25% waves exist
  right now; expect ~1 paper trade a day, validation takes weeks.
  2026-12-03 (Abdullah OK): the scan also rechecks the daily market report's risers (market_movers,
  last 3 days, age >= 7 d) through Jupiter, same filters (Scanner.mover_tokens, SCAN_MARKET_MOVERS);
  the report showed QI / KNOTS / ALLINU passing the filters but never in a scan's lists.

- 12-07 REVIEW (scheduled check-in): src/analysis/signals.py signal_study on the 5-min close model:
  gates from pool_trades flow (net buy / buy share 15-60 min, only trades with covered windows),
  smart-wallet buys 2 h (wallets with the same coin set = one entity; Birdeye PnL overlaps the
  period -> optimistic), holder change 6/24 h, market mood (median 24 h change of our pools),
  coin 48 h change, lower low; rule re-runs: no "wait for new high" (run_variant
  block_after_cancel=False), time stop x0.75/1/2/3. One-off signals_v1, /signals. Also sends the
  paper trades since the waves filter split by source (market report vs normal scan).
  RESULT signals_v1 (2026-12-07 11:08 UTC, 105 pools, 230 trades, A / B / before 26-11 / after):
  current +0.58% (+1.70 / -0.60 / +0.88 / +0.20) = honest edge still thin. Only consistent gate:
  coin NOT down > 40% in 48 h: kept 173 tr +1.66% (+2.54 / +0.53 / +1.71 / +1.60) vs same trades
  +0.35%, excluded 36 tr -5.92% -> proposed to Abdullah (paper), NOT applied yet. Flow / smart /
  holders: only 24 covered trades (flow kept for <= 12 pools since 11-29) -> inconclusive, re-test
  later. Market mood >= -5% / >= 0: mixed. Lower low: +1.01 vs +0.58 overall, not consistent.
  No "wait for new high": worse on B and late -> keep. Time stop x0.75/x1/x3 worse, x2 ~= current
  -> keep x1.5. Paper since the waves filter: 17 trades +25.02$ (report-origin PQC/QI/Slingoor
  +16.77$ in 8; Rings/Pois/HOGE/WASTED/Huss +7.56$ in 9; the "source" split in the message is wrong:
  recent_movers(30) contains almost every coin).
- LAUNCH SNIPER (Abdullah 2026-11-30, PAPER ONLY, separate table snipe_trades, never the
  paper/live books): LaunchSniper in launches.py. Every 2 min Jupiter toptrending/toptraded 5m:
  coins < 1 day old, liquidity >= 20k$, volume >= 50k$, mint+freeze authority off, not sus,
  top10 <= 35%, buy share 55-85%, mcap <= 100x liquidity (added 11-30 after ABR), holders rising -> paper buy 20$ (+2% slip); exits: stop -25%,
  trailing 20% below the peak selling everything, 24 h time stop, no price for 30 min = -100%;
  prices every 10 s (low priority); since 12-02 a new peak must hold for 2 polls and the stop needs 2 polls below it (VIDA: one odd tick showed +168%, then sold at -3%); buys/sells/new peaks logged "snipe ..."; max 5 open; Telegram messages per trade; summary in the
  launches report. Open positions in Redis meta "snipe_positions".
- Faster exits (Abdullah asked): exits poll every FAST_POLL_SEC=2 s on Jupiter's free plan (60
  req/min shared); 1 s polling would need the paid Jupiter plan. Stop overshoot ~2.3% happens in
  gap dumps that polling cannot avoid. Not changed.

## State before 2026-11-27 (history)
- Live trading OFF: the autopilot (/live auto, still enabled) switched it off on 2026-11-24
  (last 8 paper trades averaged -2.18%). It restarts by itself only when health > +2%, the
  last 10 paper trades average > 0% and 12 h passed. Kill switch: drawdown since /live auto is
  14.06 $ of 15 $ -> one more live loss stops live for good until Abdullah re-enables it.
- Real results: 19 live trades, about -19.4 $ total (6 under the autopilot: -11.42 $).
- Diagnosis 2026-11-24: data (pool candles vs Jupiter 1-min prices) and execution speed are
  fine; the bot was not taking the back-test's trades (16 missed profitable ones), mainly
  because of rests/bans after losses -> REST_AFTER_LOSS=False. Next check: 2026-11-27 (does
  the bot now take the same trades as the back-test?).
- Hourly monitor: scheduled task "FOMO-Bot: مراقبة كل ساعة" (fresh session each hour) reads
  this file; it may fix bugs and redeploy, never turns live on or raises risk.
- Railway overrides: MIN_LIQUIDITY_USD=50000, MAX_OPEN_POSITIONS=12 (paper),
  MAX_ANALYZE_PER_SCAN=80, LIVE_POSITION_USD=20, LIVE_MAX_OPEN_POSITIONS=6.
- Param overrides (Redis): zigzag_pct=0.14, entry_drop_factor=1.0, tp1_factor=0.7,
  tp2_factor=1.1, stop_drop_factor=0.7, trail_factor=0.4, min_reward_risk=1.3,
  min_stop_pct=0.07, min_trail_pct=0.05.
- Wallet ~4.5 SOL (Abdullah added 2.569 SOL on 2026-11-24).

## Open questions / next
- /whatif [mint] (2026-11-26, research only): realistic back-test with vs without the downtrend
  and lower-lows score gates (backtest skip_gates; live never uses it). Without a mint: all stored
  pools, A/B by pool hash. Abdullah asked why steady-waving but falling coins (CYBERLEEK, VEIL,
  swordcat) are rejected; relaxing the gate needs the usual >= 10% on B / not worse on A.
  Result 2026-11-26 (258 pools): no lower-lows gate +4627% (A +2326 / B +2302) vs current
  +2467% (A +1306 / B +1161), median 2.5% vs 0.6%; no downtrend gate fails (A worse). The three
  coins themselves still lose without the gates. Robustness (gate_v1): lower-lows gain is broad
  (48 pools better / 19 worse, +1625% without the top 3; pools with stale data gain too, worst
  trade unchanged -29.4%); downtrend gain is 3 pools only (rest -87%) -> keep that gate.
  APPROVED by Abdullah 2026-11-26: drop only the lower-lows gate (score() in waves.py, so
  scanner, back-test and shadow change together; keep the downtrend gate). APPLIED 2026-11-27.
  11-27 check result (one-off check1127): since the no-rest deploy only 1 paper trade (CBUCKS
  +9.1%, time stop, NOT a back-test trade: Jupiter price touched a level 2.3% above the pool
  candles' entry level); the back-test took 2 trades on watchlist coins that paper missed
  (FLOAT +17%, CBUCKS +15%; shadow showed bt_in_trade 26/11 01:26-10:41). Rests were not the
  cause; the gap is entry desync (Jupiter price vs pool candles; overall reconcile: 18 "level
  reached but bt saw no bounce", 15 "pool candle never reached the level"). Condition "trades
  match" NOT met -> lower-lows change held, asked Abdullah (apply anyway vs fix desync first).
- Shadow gate: first 10 paper trades +5.5%/trade, next ones negative; reconcile again after
  the no-rest change.
- Re-test single trailing exit on 1-minute Jupiter prices (jup_prices) after ~1 week.
- Low-liquidity experiment ENDED 2026-11-21 (3 paper trades, -8.38$: dumps jump through
  the stop). PAPER_ONLY_MIN_LIQUIDITY_USD=0; coins under 50k$ liquidity are not traded.
- Per-coin acceptance (2026-11-24): >= 2 back-test trades + positive median (bt_reject_reason);
  tested out of sample. Discovery also uses GeckoTerminal trending/top-volume pools; 24h
  volume floor 50k$.
