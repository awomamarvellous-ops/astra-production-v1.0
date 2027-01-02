"""Phase B step B4: collects what cannot be downloaded later. Public Bybit Spot data only: no keys, no orders.

    python astra_collect.py FOLDER BTC/USDT ETH/USDT        (runs until stopped)

Once a minute for each coin: the order book (spread and depth) and the latest trades. The trades are a SAMPLE: Bybit gives
at most 60 spot trades per request, so busy minutes lose some, and that is counted. Replies are kept as received in one file
per coin and hour; finished hours are compressed, listed with a checksum and never changed.
Alerts print here. To also get them in Telegram, set ASTRA_ALERT_TOKEN and ASTRA_ALERT_CHAT."""
import glob
import gzip
import hashlib
import json
import math
import os
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import astra_store as st

MANIFEST = "live_manifest.jsonl"
INTERVAL_MS = 60_000
BOOK_LEVELS, TRADES = 50, 60
MAX_AGE_MS = 60_000             # an older order book means the feed is frozen
ALERT_AFTER = 5                 # failed cycles in a row


def bybit_get(path, params):
    problem = None
    for host in st.HOSTS:
        try:
            url = "https://%s/v5/market/%s?%s" % (host, path, urllib.parse.urlencode(params))
            with urllib.request.urlopen(url, timeout=10) as resp:
                return host, resp.read().decode()
        except Exception as exc:                        # any network failure: recorded, tried again next minute
            problem = str(exc)[:80]
    raise st.Temporary("Bybit unreachable: %s" % problem)


def send_alert(text):
    print(text, flush=True)
    token, chat = os.environ.get("ASTRA_ALERT_TOKEN"), os.environ.get("ASTRA_ALERT_CHAT")
    if token and chat:
        try:
            body = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode()
            urllib.request.urlopen("https://api.telegram.org/bot%s/sendMessage" % token, body, timeout=10).close()
        except Exception as exc:                        # never print the address: it holds the token
            print("alert not sent: %s" % type(exc).__name__, flush=True)


def _book(result, received):
    """Normalised order book values, or ValueError."""
    bids = [(float(p), float(q)) for p, q in result["b"]]
    asks = [(float(p), float(q)) for p, q in result["a"]]
    if not bids or not asks or not all(math.isfinite(x) and x > 0 for level in bids + asks for x in level):
        raise ValueError("empty or impossible book")
    bid, ask, event = max(p for p, _ in bids), min(p for p, _ in asks), int(result["ts"])
    if bid >= ask:
        raise ValueError("crossed book")
    if received - event > MAX_AGE_MS:
        raise ValueError("book is %d s old" % ((received - event) // 1000))
    mid = (bid + ask) / 2
    row = {"event_time": event, "received_time": received, "bid": bid, "ask": ask, "spread_bps": (ask - bid) / mid * 10000,
           "book_reaches_100bps": min(p for p, _ in bids) <= mid * 0.99 and max(p for p, _ in asks) >= mid * 1.01}
    for bps in (10, 50, 100):
        row["bid_depth_%dbps" % bps] = sum(p * q for p, q in bids if p >= mid * (1 - bps / 10000))
        row["ask_depth_%dbps" % bps] = sum(p * q for p, q in asks if p <= mid * (1 + bps / 10000))
    return row


def _complete_lines(data):
    return data[:data.rfind(b"\n") + 1]                 # a line cut short by a crash never counted


class Collector:
    def __init__(self, root, symbols, get=bybit_get, now_ms=lambda: int(time.time() * 1000), alert=send_alert):
        self.root, self.symbols, self.get, self.now_ms, self.alert = root, symbols, get, now_ms, alert
        self.failures, self.alerted = 0, False

    def _open_file(self, symbol, now):
        folder = os.path.join(self.root, "live", symbol.replace("/", ""))
        os.makedirs(folder, exist_ok=True)
        return os.path.join(folder, time.strftime("%Y-%m-%d-%H", time.gmtime(now / 1000)) + ".jsonl")

    def _append(self, path, record):
        if os.path.exists(path):
            with open(path, "rb+") as fh:
                data = fh.read()
                fh.truncate(len(_complete_lines(data)))
        with open(path, "ab") as fh:
            fh.write((json.dumps(record, sort_keys=True) + "\n").encode())
            fh.flush()
            os.fsync(fh.fileno())

    def _fetch(self, symbol, kind, path, limit):
        """Returns True if usable. The reply, or the reason it is not data, is recorded either way."""
        record = {"symbol": symbol, "kind": kind}
        try:
            host, text = self.get(path, {"category": "spot", "symbol": symbol.replace("/", ""), "limit": limit})
            record.update(host=host, body=text)
            received = self.now_ms()
            reply = json.loads(text)
            if reply.get("retCode") != 0:
                raise ValueError("Bybit code %s" % reply.get("retCode"))
            if kind == "book":
                if reply["result"]["s"] != symbol.replace("/", ""):
                    raise ValueError("wrong coin")
                _book(reply["result"], received)
            else:
                reply["result"]["list"][0]["execId"]
        except (st.Temporary, ValueError, KeyError, TypeError, IndexError) as exc:
            record["error"] = str(exc)[:120]
        record["received_ms"] = self.now_ms()
        self._append(self._open_file(symbol, record["received_ms"]), record)
        return "error" not in record

    def cycle(self):
        self.seal()
        good = True
        for symbol in self.symbols:
            good = self._fetch(symbol, "book", "orderbook", BOOK_LEVELS) and good
            good = self._fetch(symbol, "trades", "recent-trade", TRADES) and good
        self.failures = 0 if good else self.failures + 1
        if self.failures >= ALERT_AFTER and not self.alerted:
            self.alerted = True
            self.alert("ASTRA collector ALERT: %d minutes in a row with missing data" % self.failures)
        elif good and self.alerted:
            self.alerted = False
            self.alert("ASTRA collector recovered")

    def seal(self):
        """Compresses and lists every hour that is over."""
        for path in sorted(glob.glob(os.path.join(self.root, "live", "*", "*.jsonl"))):
            current = time.strftime("%Y-%m-%d-%H", time.gmtime(self.now_ms() / 1000))
            if os.path.basename(path)[:-6] >= current:
                continue
            with open(path, "rb") as fh:
                data = gzip.compress(_complete_lines(fh.read()), 6, mtime=0)
            sha = hashlib.sha256(data).hexdigest()
            rel = os.path.relpath(path, self.root).replace(os.sep, "/")[:-6] + "-%s.jsonl.gz" % sha[:8]
            with open(os.path.join(self.root, rel) + ".tmp", "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(os.path.join(self.root, rel) + ".tmp", os.path.join(self.root, rel))
            entries, good = _entries(self.root)
            if not any(e["path"] == rel for e in entries):
                entry = {"path": rel, "sha256": sha}
                entry["chain"] = st._link(entries[-1]["chain"] if entries else "", entry)
                with open(os.path.join(self.root, MANIFEST), "ab") as fh:
                    fh.truncate(good)
                    fh.write((json.dumps(entry, sort_keys=True) + "\n").encode())
                    fh.flush()
                    os.fsync(fh.fileno())
            os.remove(path)                              # only after the sealed copy is listed

    def run(self, sleep=time.sleep):
        while True:
            started = self.now_ms()
            try:
                self.cycle()
            except OSError as exc:                       # for example a full disk
                self.alert("ASTRA collector ALERT: cannot write: %s" % exc)
            sleep(max(1.0, (INTERVAL_MS - (self.now_ms() - started)) / 1000))


def _entries(root):
    path = os.path.join(root, MANIFEST)
    if not os.path.exists(path):
        return [], 0
    with open(path, "rb") as fh:
        data = _complete_lines(fh.read())
    try:
        return [json.loads(line) for line in data.splitlines()], len(data)
    except ValueError:
        raise st.StoreError("the live manifest is damaged")


def verify(root):
    problems, previous = [], ""
    for e in _entries(root)[0]:
        if st._link(previous, e) != e.get("chain"):
            problems.append("%s: manifest chain broken" % e["path"])
        previous = e.get("chain", "")
        try:
            with open(os.path.join(root, e["path"]), "rb") as fh:
                if hashlib.sha256(fh.read()).hexdigest() != e["sha256"]:
                    problems.append("%s: contents changed" % e["path"])
        except OSError:
            problems.append("%s: missing" % e["path"])
    return problems


def files(root):
    """What a backup must hold: sealed hours and their manifest."""
    listed = [e["path"] for e in _entries(root)[0]]
    return listed + [MANIFEST] if listed else []


def _records(root, symbol):
    problems = verify(root)
    if problems:
        raise st.StoreError("live data failed verification: " + "; ".join(problems[:5]))
    folder = "live/%s/" % symbol.replace("/", "")
    paths = [os.path.join(root, e["path"]) for e in _entries(root)[0] if e["path"].startswith(folder)]
    paths += glob.glob(os.path.join(root, folder, "*.jsonl"))
    out = []
    for path in paths:
        with open(path, "rb") as fh:
            data = fh.read()
        data = gzip.decompress(data) if path.endswith(".gz") else _complete_lines(data)
        out += [json.loads(line) for line in data.splitlines()]
    return sorted(out, key=lambda r: r["received_ms"])


def rows(root, symbol):
    """Usable order book observations, oldest first."""
    for r in _records(root, symbol):
        if r["kind"] == "book" and "error" not in r:
            yield _book(json.loads(r["body"])["result"], r["received_ms"])


def summary(root):
    """Per coin and UTC day: minutes between first and last record that have a usable order book, and trade losses."""
    out = []
    folders = sorted(glob.glob(os.path.join(root, "live", "*")))
    for name in (os.path.basename(f) for f in folders):
        records, days, seen = _records(root, name), {}, None
        for r in records:
            day = time.strftime("%Y-%m-%d", time.gmtime(r["received_ms"] / 1000))
            d = days.setdefault(day, {"symbol": name, "day": day, "first": r["received_ms"], "last": 0, "minutes": set(),
                                      "errors": 0, "trade_ids": set(), "trade_samples_with_loss": 0, "spreads": []})
            d["last"] = r["received_ms"]
            if "error" in r:
                d["errors"] += 1
            elif r["kind"] == "book":
                d["minutes"].add(r["received_ms"] // INTERVAL_MS)
                d["spreads"].append(_book(json.loads(r["body"])["result"], r["received_ms"])["spread_bps"])
            else:
                ids = {t["execId"] for t in json.loads(r["body"])["result"]["list"]}
                if seen is not None and not ids & seen:     # no overlap with the last sample: trades fell between
                    d["trade_samples_with_loss"] += 1
                d["trade_ids"] |= ids
                seen = ids
        for d in days.values():
            expected = d["last"] // INTERVAL_MS - d.pop("first") // INTERVAL_MS + 1
            received, spreads = len(d.pop("minutes")), d.pop("spreads")
            d.pop("last")
            d.update(minutes_expected=expected, minutes_received=received, minutes_missing=expected - received,
                     trades=len(d.pop("trade_ids")), median_spread_bps=statistics.median(spreads) if spreads else None)
            out.append(d)
    return out


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    print("collecting %s into %s; stop with Ctrl+C" % (", ".join(sys.argv[2:]), sys.argv[1]))
    Collector(sys.argv[1], sys.argv[2:]).run()
