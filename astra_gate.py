"""Layer 4f: the regime gate. Astra only buys (spot, long-only), so it should not run trend and breakout strategies in a falling
or directionless market. A 120-day backtest of 1,824 trades showed roughly break-even results in uptrends and clearly negative
ones elsewhere. The gate refuses an accepted signal unless the market regime is allowed; the reason is recorded like any rejection."""
VALID = ("uptrend", "range", "downtrend", "transition")
ALLOWED = {"value": {"uptrend"}}                 # None means the gate is off


def parse(text):
    """'off' -> (None, ''); 'uptrend,range' -> ({'uptrend','range'}, ''); bad input -> (None, error)."""
    text = (text or "").strip().lower()
    if text in ("off", "none", "all"):
        return None, ""
    names = [x for x in text.replace(" ", "").split(",") if x]
    bad = [x for x in names if x not in VALID]
    if not names or bad:
        return False, "Use /gate off, or a list of: %s (for example /gate uptrend,range)" % ", ".join(VALID)
    return set(names), ""


def set_allowed(text):
    allowed, err = parse(text)
    if allowed is False:
        return False, err
    ALLOWED["value"] = allowed
    return True, ""


def describe():
    a = ALLOWED["value"]
    return "OFF (every regime may trade)" if a is None else "trading only when the 4h regime is: " + ", ".join(sorted(a))


def gate(fn, regime_fn=None):
    """Wraps a strategy function. A signal the strategy accepted is turned into a rejection when the regime is not allowed."""
    def inner(sym, c1, c4, cfg):
        sig = fn(sym, c1, c4, cfg)
        allowed = ALLOWED["value"]
        if allowed is None or not sig.accepted:
            return sig
        rf = regime_fn
        if rf is None:
            from astra_features import compute_features

            def rf(a, b):
                f = compute_features(a, b, None, is_btc=True)
                return f["regime"] if f else "unknown"
        regime = rf(c1, c4)
        if regime not in allowed:
            sig.accepted = False
            sig.reject_reason = "regime gate: market is %s, trading only in %s" % (regime, ", ".join(sorted(allowed)))
        return sig
    inner.__name__ = getattr(fn, "__name__", "gated")
    return inner


def gate_all(strategies, regime_fn=None):
    return {name: gate(fn, regime_fn) for name, fn in strategies.items()}
