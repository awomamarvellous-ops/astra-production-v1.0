"""Layer 2: hard safety gates. Run at startup; the live-trading path does not exist in this code."""
from astra_config import ALLOWED_ENVIRONMENTS, ALLOWED_MODES, ConfigError


def validate_safety(s):
    if s.safety.allow_live_trading:
        raise ConfigError("allow_live_trading must be false. LIVE trading is not supported.")
    if s.safety.allow_withdrawals:
        raise ConfigError("allow_withdrawals must be false.")
    if not s.safety.require_stop_loss:
        raise ConfigError("require_stop_loss must be true.")
    if s.exchange.environment not in ALLOWED_ENVIRONMENTS:
        raise ConfigError("environment must be one of %s, got '%s'." % (ALLOWED_ENVIRONMENTS, s.exchange.environment))
    if s.trading.mode not in ALLOWED_MODES:
        raise ConfigError("mode must be one of %s." % (ALLOWED_MODES,))
    if s.exchange.market != "spot":
        raise ConfigError("Only the spot market is supported.")
    if s.strategy.min_risk_reward < 1.0:
        raise ConfigError("min_risk_reward must be >= 1.0.")
    if not (0 < s.risk.risk_per_trade_pct <= 2.0):
        raise ConfigError("risk_per_trade_pct must be between 0 and 2.")
    if s.risk.leverage != 1:
        raise ConfigError("leverage must be 1 (spot trading only, no borrowing).")
    if s.risk.max_open_risk_pct < s.risk.risk_per_trade_pct:
        raise ConfigError("max_open_risk_pct must be at least risk_per_trade_pct.")
    if not (0 < s.risk.weekly_loss_limit_pct <= 20) or not (0 < s.risk.max_drawdown_pct <= 50):
        raise ConfigError("weekly_loss_limit_pct must be 0-20 and max_drawdown_pct 0-50.")
    if s.risk.max_consecutive_losses < 1 or s.risk.loss_pause_hours < 0:
        raise ConfigError("max_consecutive_losses must be at least 1 and loss_pause_hours cannot be negative.")
    if not (10 <= s.risk.max_exposure_pct <= 100):
        raise ConfigError("max_exposure_pct must be between 10 and 100.")
    if s.risk.maximum_open_trades < 1:
        raise ConfigError("maximum_open_trades must be at least 1.")


def is_owner(s, telegram_user_id):
    return telegram_user_id is not None and telegram_user_id == s.owner_id
