"""SIMULATION ONLY: a long perpetual futures position with isolated margin. No exchange access, no keys, not used by the bot.
All rates are assumptions to be changed, not quotes. Real funding varies and can be negative."""
from dataclasses import dataclass


@dataclass(frozen=True)
class PerpTerms:
    fee: float = 0.00055              # per side
    slip: float = 0.0004              # per side
    funding: float = 0.0001           # paid by the long every 8 hours
    maintenance: float = 0.005


def liquidation_price(entry, leverage, terms):
    return max(entry * (1 - 1 / leverage + terms.maintenance), 0.0)


def trade(entry, exit_price, low, hours, leverage, terms=PerpTerms()):
    """Result as a share of the margin put up (-1.0 = all of it)."""
    paid = entry * (1 + terms.slip)
    liq = liquidation_price(paid, leverage, terms)
    liquidated = low <= liq
    if liquidated:
        return -1.0, True
    sold = exit_price * (1 - terms.slip)
    funding = terms.funding * int(hours // 8)
    ret = leverage * (sold / paid - 1 - terms.fee * (1 + sold / paid) - funding)
    return max(ret, -1.0), False
