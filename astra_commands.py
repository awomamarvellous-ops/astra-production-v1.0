"""Safety for commands that can change trading: they must be fresh, sent after this process started, and run only once.
Read-only commands are never affected.

Emergency shutdown (/stop, /kill, the STOP buttons) is the exception: it runs at any age, once per message. Stopping can only
block new orders, never remove protection, so running it late is safe."""
import time

MAX_AGE = 60                      # seconds
EMERGENCY = {"/stop", "/kill"}
ALWAYS = {"/resume", "/close", "/auto", "/strategy", "/watch", "/fund", "/confirmaccount"}
WITH_ARGUMENT = {"/protect": ("on", "off"), "/adopt": ("confirm",), "/accept": ("confirm",),
                 "/demotest": ("stop", "target", "cleanup")}
ANY_ARGUMENT = {"/gate", "/baseline"}


def is_trading_command(text):
    parts = text.split()
    cmd, args = parts[0].split("@")[0].lower(), [a.lower() for a in parts[1:]]
    if cmd in ALWAYS:
        return True
    if cmd in ANY_ARGUMENT:
        return bool(args)
    return bool(args) and args[0] in WITH_ARGUMENT.get(cmd, ())


def is_trading_button(data):
    return data.startswith(("yes:", "ok:", "no:")) or data in ("m:resume", "m:auto")


def emergency(command):
    """'run' for an exact emergency command, 'unclear' if something follows it, None for any other command."""
    parts = command.split()
    if not parts or parts[0].split("@")[0].lower() not in EMERGENCY:
        return None
    return "run" if len(parts) == 1 else "unclear"


def handled(conn, key):
    return conn.execute("SELECT 1 FROM handled_commands WHERE key=?", (key,)).fetchone() is not None


def mark(conn, key, now=None):
    with conn:
        conn.execute("INSERT OR IGNORE INTO handled_commands(key, at) VALUES(?,?)", (key, time.time() if now is None else now))


def refuse(conn, keys, sent_at, started, now=None):
    """None if the command may run (and is now marked as handled), else the reason it must not.
    `sent_at` is Telegram's time for the message; `keys` identify it."""
    now = time.time() if now is None else now
    if not sent_at:
        return "its time is unknown"
    if now - sent_at > MAX_AGE:
        return "it is more than %d seconds old" % MAX_AGE
    if sent_at < int(started):
        return "it was sent before Astra last started"
    with conn:                                    # recorded BEFORE running: a crash can lose a command, never repeat it
        conn.execute("DELETE FROM handled_commands WHERE at < ?", (now - 7 * 86400,))
        new = [conn.execute("INSERT OR IGNORE INTO handled_commands(key, at) VALUES(?,?)", (k, now)).rowcount for k in keys]
    return None if all(new) else "it was already handled"
