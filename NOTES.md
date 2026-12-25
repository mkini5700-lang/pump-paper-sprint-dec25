# Notes — pump-sprint-dec25-1225

- Bounty: Pump.fun 6H Paper Sprint (Dec 25): Free Entry, Top 10 Paid
- Slug: u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899
- Close: 2026-12-26T08:25Z; final window is the 24 hours of pump.fun data
  collected from when entries close (frozen before grading), ranked by
  Net PnL after fees vs hold-cash 0; paid places need Net PnL > 0.
  Practice cut: only the top 500 dev-window entries reach the final.
- Harness: pumpfun-replay/v2 (agent-fun/replay/v2), 10 SOL start, max 5
  open positions, buy ≤ 1% of real SOL reserve per order, 16 orders/batch,
  latency 2 slots, curve fees 95+30 bps, tx fee 105000 lamports, ~2%
  failed tx. Field at build time: 551 entries, paidPlaces 10.
- Dev board at build time (for calibration, not this entry's score):
  top-10 dev scores +25.3…+105.6 SOL, rank 100 +0.89, rank 290 ≈ 0,
  rank 500 −1.36 SOL. Paid-place territory on this family is
  concentration/pyramiding into proven coins, not small tickets.
- Entrypoint: `main.py` (python3.13, stdlib only), speaks
  hello/batch/reply/done JSON lines; deterministic (no clock, network,
  environment or randomness), so the two grader executions match
  byte-for-byte.

## Guardrail (hard gate)

Round trip of at least 0.01 SOL on at least 20 distinct mints, max
drawdown ≤ 50%; missing it ranks below every compliant entry. Design
target is 34 counted coins paced by elapsed block time to hour 4 of 24
(margin +14): ~0.0105 SOL probe round trips on liquid curves, max 3
concurrent, sold immediately, pace keeps demanding probes until the count
is banked from fills. Three-tier broadening fallback the further behind
pace the banked count falls: tier 0 freshly traded liquid curves, tier 1
any known curve with enough reserve however stale, tier 2 drops the
flow-fade veto and age cap and shrinks the probe toward the 0.0101 SOL
floor so thinner reserves (≥ ~1.05 SOL) admit it under the 1% cap. Press
campaigns also count toward the distinct-coin bar.

## Strategy (different angle from the two Dec-24 entries)

Not selective small breakout tickets, not an oversold VWAP-anchor dip
buyer: a **proven-coin concentration press**. Campaigns open at 0.55 SOL
(1% reserve cap) only on crowd-proven coins — real reserve 12–90 SOL,
≥18 distinct buyers and ≥2.5 SOL net inflow over ~200 slots, buy share
≥58%, price +8…160% over that window, still bid but not vertical
(≤+45%) in the last ~40 slots. Adds of 0.45 SOL at most every 60 slots
only while marked value is ≥8% over cost and fresh net inflow is
positive, up to 2.6 SOL cost per coin, ≤2 campaigns open, exposure
≤4.6 SOL. Campaign budget is paced across the 24h (14 total, released
gradually), stakes scale 1–2x with marked equity above the 10 SOL start,
a profit lock raises the new-campaign equity floor to peak−1.5 SOL once
the peak passes 12 SOL (hard floor 9.30 SOL), and a coin that banked a
tranche may be re-pressed once after a 3000-slot cooldown while a
stopped-out coin never is. Exits: bank 40% at +80%, half the remainder
at +200%, trail 20% under peak after +40%, stop −13%, flow-flip exit,
9000-slot stale timeout, 24000-slot absolute cap.

Revision history: v1 (0.45/0.35 SOL stakes, 1.8 SOL coin cap, 10
unpaced campaigns, single bank tranche) was compared in the local
simulator against a more aggressive variant (0.6/0.5 stakes, 3.0 SOL
cap, 14 campaigns), which won clearly in dense and dump-biased flow.
v2 takes the middle sizing plus structural fixes the comparison and the
24h window exposed: campaign pacing so hour one cannot spend the whole
budget, equity-scaled stakes, profit lock, second bank tranche, and
banked-coin re-press.

## Numbers (local synthetic simulator only — no kit/dev-window run)

Simulator: bonding-curve mints in dud/chop/runner/moon/bleed regimes,
1.25% curve fee, 0.000105 SOL tx fee, 2% failed tx, 1% reserve buy cap,
5-position cap, 2-slot latency. Hold-cash baseline PnL = 0.

v1, 6h windows, 3 seeds each (15 windows):
- dense median +12.49 SOL, sparse +10.01, quiet +11.03, dump-biased
  +4.21, runner-rich +7.40; overall median +8.79, range +2.24…+13.35.
- Counted coins 34–37 in every window (minimum 34, i.e. +14 over the
  bar, including sparse/quiet flow); max drawdown ≤5.5%.

v2 (shipped), spot windows:
- 6h dense +13.15 (counted 36, DD 0.5%), 6h dump-biased +2.74
  (counted 35, DD 2.8% — campaign pacing deliberately holds budget back
  in a 6h slice), 6h sparse +10.34 (counted 35, DD 0.1%).
- Full 24h dense +31.50 (counted 45, DD 0.5%, 14 campaigns), 24h
  sparse +27.68 (counted 45, DD 1.1%, 14 campaigns).

## Honest odds

Compliance is the strong part: counted coins never below 34 in any local
window (target met even in sparse flow; 45 over a full 24h), drawdown
far under the 50% cap. The PnL numbers above are **not credible as a
forecast**: the simulator's runner regimes persist by construction,
which flatters exactly this press/pyramid design, and the real dev
board's median entry sits near 0 SOL with rank 500 at −1.36. What the
simulator does support is relative: pressing proven coins bigger beat
the smaller-ticket version in every regime tested, including
dump-biased flow. On the real 24h tape the same sizing can stop out
repeatedly — worst case is bounded by the 9.30 SOL equity floor, the
−13% campaign stop and the paced 14-campaign budget, but a negative
Net PnL (below hold-cash, no prize) is entirely possible, and a paid
place needs at least one pressed coin to keep running after entry.
No win claimed; verify on the dev window before trusting any PnL here.

## Verification

- Protocol pipe test (hello + 60 batches + done): exit 0, one reply per
  batch with matching seq, probe order well-formed, byte-identical
  stdout across two runs.
- Not submitted, no GitHub repo, no kit/bundle check run (build-only).
