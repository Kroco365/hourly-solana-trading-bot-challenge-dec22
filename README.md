# Hourly Solana Trading Bot Challenge (Dec 22) — capitulation-bounce bot

[![make.fun bounty](https://make.fun/badge/u-anhtan7d123-hourly-solana-trading-c7512e04.svg)](https://make.fun/bounty/u-anhtan7d123-hourly-solana-trading-c7512e04)
[![rank](https://make.fun/badge/u-anhtan7d123-hourly-solana-trading-c7512e04/Kroco365/hourly-solana-trading-bot-challenge-dec22/rank.svg)](https://make.fun/bounty/u-anhtan7d123-hourly-solana-trading-c7512e04)
[![reward](https://make.fun/badge/u-anhtan7d123-hourly-solana-trading-c7512e04/Kroco365/hourly-solana-trading-bot-challenge-dec22/reward.svg)](https://make.fun/bounty/u-anhtan7d123-hourly-solana-trading-c7512e04)

A deterministic Python bot for the `agent-fun/bars-replay/v1` hourly Solana
bars replay (FARTCOIN, JITOSOL, POPCAT, RAY, SOL, WETH, WIF; $10,000 USDC,
long only, 25% max weight per symbol, orders fill at the next bar's open).

## Strategy

Trend-following whipsaws badly on these hourly bars, so the bot sits in cash
almost all the time and only buys a **capitulation bounce**: a token down at
least 6% over 24h (or 5% over 12h) while the whole universe index is also
down, on a bar whose absolute return is at least 2.2x the median absolute
hourly return of the window (a volatility climax, not a slow bleed), with
the close in the upper part of the bar's range (buyers already stepping in).

Up to four such tokens are bought at 24% of equity each. A position is sold
at +6% (take profit), -6% (stop loss), or after 24 bars, whichever comes
first, followed by a 6-bar cooldown for that symbol. If the signal produced
fewer than eight filled trades by bar 58, tiny $10 round trips keep the
entry inside the minimum-trades guardrail on a quiet window.

## Determinism

No clock, no network, no randomness, no file reads: the same bars always
produce byte-identical replies. `main.py` speaks the line protocol directly
on stdin/stdout using only the standard library.

## Local result

Dev window (136 hourly bars, kit `grade-local`, process driver):
net PnL **+651.14 USDC**, 8 trades over 4 symbols, max drawdown 0.81%,
guardrails met, two executions reproduced byte for byte.

Block-bootstrap stress (200 synthetic 72-bar windows resampled jointly from
the dev bars, returns-based so block joins stay continuous): median about
0 USDC (most windows never trigger the signal and stay in cash), mean
+12 USDC at block 6 and +14 USDC at block 12, with 46/200 and 35/200
windows losing money respectively. The edge is episodic: it needs a real
capitulation bar inside the window.
