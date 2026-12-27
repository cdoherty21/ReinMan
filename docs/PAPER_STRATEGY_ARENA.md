# Prospective profitability competition (paper-v1)

The existing king and live model accuracy arena remain intact. Scheduled or CLI training continues fitting and evaluating new candidates, but automatic accuracy-only promotions and rollbacks are held; log-loss alone does not establish profitability. This separate experiment
asks a different question: can a strategy return more money than it hypothetically
stakes, and outperform the race-day market favorite on matched bets? There is no
payment, bookmaker integration, real wagering or automatic promotion.

## Frozen v1 decision policy

Use the first available complete live tote observation within 16 minutes of the
scheduled post and no more than five minutes old. Ten decisions are committed in
one append-only race record, including passes, price and reason. Require at least
three unambiguously separate betting interests (skip coupled/ambiguous fields);
do not use morning lines as executable prices. Capture time, original post time,
quote time, track, surface, distance and king model version are retained. A later
quote cannot replace a committed race. A revised actual post before capture
invalidates the observation. Existing board-read limits and scheduling are unchanged.

1. Market favorite: lowest live tote price, always one $2 paper win bet.
2. King value: maximum estimated EV >= 15%, king probability >= .10, odds <= 8/1.
3. Fundamental value: same gate using the king's no-market probability component
   (pass when absent).
4. Market-shrunk value: 25% king probability, 75% normalized live-implied market;
   estimated EV >= 10%, probability >= .10, odds <= 8/1.
5. Speed: mean race-relative ranks of available prior speed figure measures.
6. Pace: pace advantage plus late figure in a projected hot pace, early figure
   otherwise. Pass if the pace scenario or comparable measurements are missing.
7. Connections: observed 30-day jockey/trainer win rates, no unobserved prior
   promoted to a measurement.
8. Course: prior track, surface, distance in-the-money form ranks.
9. Recent form: last-three in-the-money, win rate and in-the-money form ranks.
10. Tote shortener: live total-return price at least 20% shorter than the morning
    line (a signal, not an actual price trajectory); largest shortening.

Rank strategies require comparable nonconstant values for at least half the
field (at least three runners); average available metric ranks without inventing
missing figures. Pass if top-ranked horse is outside 1–8/1. Tote-shortener uses
the same price range. Ties follow the existing field order. These simple rules
are preregistered research hypotheses, not historical backtest winners. The
king-based rules follow the official champion *as of capture*, so their result
measures that fixed meta-policy rather than one immutable fitted artifact. New
hypotheses require a new prospectively registered campaign, not edits to v1.

## Settlement and accounting

Exactly $2 per selected straight win bet; no exotics and no bet sizing. Official
$2 payout (including returned stake) determines a winner's return, not the
observed tote price. Dead heats use official payoffs, scratches/cancellations
are voids, and unknown starters or missing/conflicting payoffs remain pending
then explicitly unpriced after seven days. The ledger never records a missing
result as a loss or invents a payoff. ROI = (official returned − priced stakes) /
priced stakes; void/unpriced/pass counts are shown separately. Comparison with the
market favorite uses only matched priced races and reports difference in net
return per dollar staked. Track, surface, distance, and observed odds-band
breakdowns are exploratory and must not be used to retroactively alter bets.

A paper research candidate may be identified only at prespecified cumulative
60-calendar-day checkpoints, after seven further days for settlement: at least
500 priced bets, 500 paired bets, 30 independent race dates in each comparison,
95% matched coverage, no unpriced picks or outstanding older races, and positive
one-sided day-cluster t lower bounds for both ROI and matched improvement.
The approximate family-wide significance budget (0.05) is conservatively split
among nine challengers and geometrically across repeated checkpoint looks.
Intervals are estimates, not guarantees, and don't eliminate all market or
data-selection risk. No strategy is deemed a proven future winner or promoted
automatically. The existing accuracy crown remains independent.

## Free-tier operational design

No new feeds, schedules, or paid services. Capture uses the existing prediction
inputs; one ledger row holds all ten decisions and one settlement update records
the outcome. Optional work is admitted under the existing stats budget and
process guard; new capture also refuses to consume the reserved D1 storage
headroom (450 MB threshold). Fewer recorded races are preferable to degrading
race-day data. Incomplete official documents retry no sooner than two hours;
bounded batches of 60 settle, reusing the existing official result cache.
Settlement marks that date dirty; only changed dates are read again. The UI
reads a cached global aggregation and at most 20 records per indexed history
page; the user can filter breakdowns and load older decisions without reading
the full ledger. Original prediction, model, wager and historical records are
untouched. The new screen starts empty, with no invented historical results.
