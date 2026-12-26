"""SIMULATION ONLY: a long spot position bought partly with borrowed money. No exchange access, no keys, not used by the bot.
All rates are assumptions to be changed, not quotes."""
from dataclasses import dataclass


@dataclass(frozen=True)
class MarginTerms:
    fee: float = 0.001                # per side
    slip: float = 0.0004              # per side
    borrow_apr: float = 0.10          # yearly interest on the borrowed part
    maintenance: float = 0.05         # forced sale when own money falls to this share of the position's value


def liquidation_price(entry, leverage, terms):
    """Price at which equity / position value reaches the maintenance level. None without borrowing."""
    if leverage <= 1:
        return None
    return entry * (1 - 1 / leverage) / (1 - terms.maintenance)


def trade(entry, exit_price, low, hours, leverage, terms=MarginTerms()):
    """Result as a share of the money put up (-1.0 = all of it). `entry` and `exit_price` are market prices before slippage;
    `low` is the lowest price seen while held."""
    paid = entry * (1 + terms.slip)
    liq = liquidation_price(paid, leverage, terms)
    liquidated = liq is not None and low <= liq
    sold = (liq if liquidated else exit_price) * (1 - terms.slip)
    interest = max(leverage - 1, 0) * terms.borrow_apr * hours / 8760
    ret = leverage * (sold * (1 - terms.fee) / paid - 1 - terms.fee) - interest
    return max(ret, -1.0), liquidated
