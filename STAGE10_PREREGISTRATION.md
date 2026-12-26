# Stage 10 leverage simulation, fixed on 2026-12-25 before running

Question: how does leverage change the results of signals already tested? It is NOT a search for a profitable leverage.
Signals: the four live strategies and the four research candidates, their own stops and exits, all of history.
One account, one position at a time (signals that start while one is open are skipped), compounded.
Position value = leverage x the unlevered size (0.5% of equity at risk to the stop, capped at 40% of equity).
Leverage 1, 2, 3, 5. Own money on each position = position value / leverage.
Default assumptions in sim_margin.py and sim_perp.py, plus a stress case: borrowing 30% a year, funding 0.05% per 8 hours,
slippage doubled. No leverage is adopted whatever the outcome.
