"""Stand-in for Bybit's paged history (default 50, max 100, cursor, 7-day window), shared by the recovery tests."""
import time

from astra_exchange import DemoClient

DAY = 86_400_000
NOW = lambda: int(time.time() * 1000)


class PagedBybit(DemoClient):
    """The real client code, talking to a paging stand-in."""
    def __init__(self, fills=(), orders=()):
        self.fills, self.orders = list(fills), list(orders)

    def _request(self, method, path, params=None, body=None, signed=True):
        p = params or {}
        if path == "/v5/execution/list":
            rows = [f for f in self.fills if not p.get("orderId") or f["orderId"] == p["orderId"]]
            if not p.get("orderId"):
                start = p.get("startTime", NOW() - 7 * DAY)
                rows = [f for f in rows if start <= int(f["execTime"]) <= min(start + 7 * DAY, p.get("endTime", NOW()))]
            limit = min(int(p.get("limit", 50)), 100)
        else:
            rows, limit = self.orders, min(int(p.get("limit", 20)), 50)
        first = int(p.get("cursor") or 0)
        more = str(first + limit) if first + limit < len(rows) else ""
        return {"list": rows[first:first + limit], "nextPageCursor": more}


