"""Stage 9: what Botler knows about ASTRA itself. READ-ONLY: it reads Astra's own source, documents, settings and records and
quotes them with their location. It never writes, never runs what it reads, and hides anything that looks like a secret."""
import ast
import glob
import math
import os
import re
from dataclasses import asdict

import astra_intents as intents
from astra_config import VERSION
from astra_db import get_state

ROOT = os.path.dirname(os.path.abspath(__file__))
STOP = set("the and for with does how what where which why when is are was did can you astra bot its this that from into about "
           "code file function module show tell work works calculated implemented".split())
SECRET = re.compile(r"(?i)\b([\w]*(?:api[_-]?key|api[_-]?secret|secret|token|password|owner_id)[\w]*)(\s*[:=]\s*)([^\s,)\]}]+)")
_cache = {}


def redact(text, env=None):
    env = os.environ if env is None else env
    for name, value in env.items():
        if value and len(value) >= 6 and re.search(r"(?i)key|secret|token|password|owner", name):
            text = text.replace(value, "***")
    return SECRET.sub(lambda m: m.group(1) + m.group(2) + "***", text)


def words(text):
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", text)
    out = []
    for w in re.findall(r"[a-z]{2,}", text.lower().replace("_", " ")):
        if w not in STOP:
            w = w[:-3] if len(w) > 6 and w.endswith("ing") else w
            out.append(w[:-1] if len(w) > 3 and w.endswith("s") else w)
    return out


def code_index(root=ROOT):
    """Every module, class and function of the bot: (file, line, name, docstring, source)."""
    if ("code", root) not in _cache:
        items = []
        for path in sorted(glob.glob(os.path.join(root, "*.py"))):
            name = os.path.basename(path)
            if name.startswith(("test_", "check_")) or name == os.path.basename(__file__):
                continue
            with open(path, encoding="utf-8") as fh:
                source = fh.read()
            try:
                tree = ast.parse(source)
            except SyntaxError:
                continue
            lines = source.split("\n")
            if ast.get_docstring(tree):
                items.append((name, 1, name[:-3], ast.get_docstring(tree), "\n".join(lines[:12])))
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
                    body = "\n".join(lines[node.lineno - 1:node.end_lineno])
                    items.append((name, node.lineno, node.name, ast.get_docstring(node) or "", body))
        _cache["code", root] = items
    return _cache["code", root]


def document_index(root=ROOT):
    """Documents split at their headings: (file, line, heading, text)."""
    if ("docs", root) not in _cache:
        items = []
        for path in sorted(glob.glob(os.path.join(root, "*.md"))):
            with open(path, encoding="utf-8", errors="replace") as fh:
                lines = fh.read().split("\n")
            start = 0
            for i in range(1, len(lines) + 1):
                if i == len(lines) or lines[i].startswith("#"):
                    block = "\n".join(lines[start:i]).strip()
                    if block:
                        items.append((os.path.basename(path), start + 1, lines[start].lstrip("# "), block))
                    start = i
        _cache["docs", root] = items
    return _cache["docs", root]


def _rank(items, question, fields, limit, prefer=None):
    """Rare words count for more; a match in the name beats one in the text."""
    wanted = set(words(question))
    bags = [[set(words(item[i])) for i, _ in fields] for item in items]
    weight = {w: math.log(1 + len(items) / (1 + sum(any(w in b for b in bag) for bag in bags))) for w in wanted}
    scored = []
    for item, bag in zip(items, bags):
        score = sum(weight[w] * max([boost for (_, boost), b in zip(fields, bag) if w in b] or [0]) for w in wanted)
        if score > 0:
            scored.append((score * (1.5 if prefer and prefer in item[0] else 1), -len(item[-1]), item))
    return [item for _, _, item in sorted(scored, key=lambda s: (s[0], s[1]), reverse=True)[:limit]]


def search_code(question, limit=3, root=ROOT):
    hits = _rank(code_index(root), question, ((2, 4), (3, 2), (4, 1)), limit)
    if not hits:
        return "No matching code found. Try naming the thing, for example: position size, trailing, partial sell."
    out = []
    for name, line, item, doc, source in hits:
        excerpt = "\n".join(source.split("\n")[:8])
        out.append("%s line %d, %s\n%s\n%s" % (name, line, item, " ".join(doc.split())[:200], excerpt[:380]))
    return redact("\n\n".join(out))


def search_documents(question, limit=2, root=ROOT):
    hits = _rank(document_index(root), question, ((0, 3), (2, 3), (3, 1)), limit, prefer="REPORT")
    if not hits:
        return "Nothing in the project documents matches that."
    return redact("\n\n".join("%s line %d\n%s" % (name, line, text[:650]) for name, line, _, text in hits))


def settings_text(bot):
    """The settings in force now. No keys, ids or paths."""
    state = lambda k, d="": get_state(bot.conn, k, d)
    lines = ["Settings in force (version %s):" % VERSION,
             "Risk: " + ", ".join("%s=%s" % kv for kv in sorted(asdict(bot.s.risk).items())),
             "Strategy: " + ", ".join("%s=%s" % kv for kv in sorted(asdict(bot.s.strategy).items())),
             "Watchlist: " + ", ".join(bot.watchlist()),
             "Emergency stop: %s | research monitor: %s" % ("ON" if state("halted", "0") == "1" else "off",
                                                            state("research_monitor", "on"))]
    return redact("\n".join(lines))


def operations_text(bot):
    """What is going on now, from Astra's own records."""
    halted = get_state(bot.conn, "halted", "0") == "1"
    pending = intents.pending(bot.conn, bot.env)
    failed = bot.conn.execute("SELECT created_at, symbol, side, note FROM order_intents WHERE status='failed' AND environment=? "
                              "ORDER BY created_at DESC LIMIT 3", (bot.env,)).fetchall()
    events = bot.conn.execute("SELECT kind, COUNT(*) AS n, MAX(created_at) AS last FROM risk_events WHERE "
                              "created_at >= datetime('now','-7 days') GROUP BY kind ORDER BY last DESC").fetchall()
    lines = ["Version %s | emergency stop %s%s" % (VERSION, "ON" if halted else "off",
                                                  " (%s)" % get_state(bot.conn, "halt_reason", "") if halted else ""),
             "Open positions: %d | unresolved orders: %d" % (len(bot.broker.open_trades()), len(pending)),
             "Research monitor: " + (bot.research.note if bot.research else "not running")]
    lines += ["Order not placed: %s %s %s (%s)" % (r["created_at"], r["side"], r["symbol"], r["note"]) for r in failed]
    lines.append("Risk events, last 7 days: " + (", ".join("%s x%d (last %s)" % (e["kind"], e["n"], e["last"]) for e in events)
                                                 or "none recorded"))
    return redact("\n".join(lines))
