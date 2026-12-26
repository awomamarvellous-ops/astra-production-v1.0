"""Layer 10c: the inline-button dashboard. Plain text + emoji, so it can never break on Telegram formatting."""


def bar(pct, width=10):
    pct = max(0.0, min(100.0, pct))
    filled = int(round(pct / 100.0 * width))
    return "▓" * filled + "░" * (width - filled)


def _b(text, data):
    return {"text": text, "callback_data": data}


# Buttons that stay under the chat (Telegram "reply keyboard"): label -> action
ROWS = [[("📊 Status", "status"), ("💼 Positions", "positions"), ("🛡 Protection", "protect")],
        [("💰 P&L", "pnl"), ("⚠️ Risk", "risk"), ("🌡 Market", "regime")],
        [("🔬 Research", "research"), ("🧠 ML", "ml"), ("🤖 Auto", "auto")],
        [("🛑 STOP", "stop"), ("▶️ Resume", "resume"), ("☰ More", "more")]]
BUTTONS = {label: action for row in ROWS for label, action in row}


def keyboard():
    return {"keyboard": [[{"text": label} for label, _ in row] for row in ROWS], "resize_keyboard": True,
            "is_persistent": True, "input_field_placeholder": "Tap a button or ask a question"}


def confirm_buttons(yes, data):
    return [[_b(yes, data), _b("✖ Cancel", "m:menu")]]


def menu_buttons(auto_on, halted):
    return [
        [_b("📊 Status", "m:status"), _b("📍 Positions", "m:positions")],
        [_b("🎯 Signals", "m:signals"), _b("🛡 Risk", "m:risk")],
        [_b("🧠 Strategies", "m:strategies"), _b("🧭 Regime", "m:regime")],
        [_b("🔎 Insights", "m:insights"), _b("🚫 Rejected", "m:rejected")],
        [_b("📈 Equity chart", "m:chart_equity"), _b("📉 Drawdown", "m:chart_drawdown")],
        [_b("📊 Strategy chart", "m:chart_strategies"), _b("📉 Drawdown stats", "m:drawdown")],
        [_b("🤖 Auto: ON ✅" if auto_on else "🤖 Auto: OFF", "m:auto"),
         _b("▶ Resume" if halted else "🛑 STOP", "m:resume" if halted else "m:stop")],
        [_b("🩺 Health", "m:health"), _b("🔐 Verify", "m:verify"), _b("🔁 Reconcile", "m:reconcile")],
        [_b("💼 Account", "m:account"), _b("📒 Equity", "m:equity"), _b("💰 Balances", "m:balances")],
        [_b("🧾 P&L", "m:pnl"), _b("💸 Fees", "m:fees"), _b("🔍 Audit", "m:audit")],
        [_b("🧠 ML", "m:ml"), _b("🔬 Research", "m:research")],
        [_b("💾 Backup", "m:backup"), _b("📤 Export data", "m:export")],
    ]


def nav_buttons(view):
    return [[_b("⬅ Menu", "m:menu"), _b("🔄 Refresh", "m:" + view)]]
