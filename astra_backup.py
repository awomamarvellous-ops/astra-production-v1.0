"""Layer 7b: survive free-host restarts. The database is sent to your Telegram chat and pinned;
on a fresh start with no database, the pinned copy is downloaded and restored."""
import gzip
import hashlib
import json
import logging
import os
import tempfile
import time

import astra_manifest as manifest

from astra_db import get_state, set_state
from astra_exchange import ExchangeError
from astra_history import connect_history, history_path

log = logging.getLogger("astra")
COMPRESS_ABOVE = 8_000_000       # Telegram bots can only download 20 MB, so large databases are compressed
WARN_ABOVE = 16_000_000
RESTORE_LIMIT = manifest.RESTORE_LIMIT
REQUIRED_TABLES = {"signals", "trades", "equity_snapshots", "runtime_state"}


def snapshot_bytes(conn, history_parts=(), rejected_parts=()):
    return manifest.snapshot(conn, history_parts, rejected_parts)


def valid_db_bytes(data):
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        with open(path, "wb") as f:
            f.write(data)
        return manifest.check_file(path)[0]
    finally:
        os.remove(path)


class BackupManager:
    def __init__(self, api, chat_id, enabled=True):
        self.api, self.chat_id, self.enabled = api, chat_id, enabled
        self.restored_msg_id = None
        self.restore_failed = False
        self.last_ok = None       # epoch seconds of last successful backup
        self.last_try = None      # epoch seconds of the last attempt (success or not)
        self.last_error = ""

    def restore_if_missing(self, db_path):
        """Call BEFORE opening the database. Returns a short human-readable status."""
        if not self.enabled:
            return "backups disabled"
        if db_path != ":memory:" and os.path.exists(db_path) and os.path.getsize(db_path) > 0:
            return "using local database"
        try:
            chat = self.api.call("getChat", chat_id=self.chat_id)
            pinned = chat.get("pinned_message")
            doc = (pinned or {}).get("document")
            if not doc:
                return "fresh start (no backup found)"
            data = manifest.unpack(self.api.download_file(doc["file_id"]))
            folder = os.path.dirname(db_path) or "."
            os.makedirs(folder, exist_ok=True)
            fd, tmp = tempfile.mkstemp(suffix=".restore", dir=folder)
            os.close(fd)
            try:
                with open(tmp, "wb") as f:
                    f.write(data)
                good, problem, info = manifest.check_file(tmp)
                if not good:
                    self.restore_failed = True
                    return "backup found but it failed validation (%s) - starting STOPPED" % problem
                for suffix in ("-wal", "-shm"):          # left-overs of another database must never be replayed
                    if os.path.exists(db_path + suffix):
                        os.remove(db_path + suffix)
                os.replace(tmp, db_path)
            finally:
                if os.path.exists(tmp):
                    os.remove(tmp)
            self.restored_msg_id = pinned.get("message_id")
            note = "restored from your pinned Telegram backup" + (" (verified)" if info else " (older format, not verifiable)")
            target = history_path(db_path)
            rejected = (info or {}).get("rejected", [])
            if info and (info["history"] or rejected) and not os.path.exists(target):
                try:
                    note += "; %d candles of history restored" % manifest.rebuild_history(self.api, info["history"], target, rejected)
                except (ExchangeError, OSError) as exc:
                    note += "; candle history NOT restored (%s) - use /data load" % exc
            return note
        except ExchangeError as exc:
            self.restore_failed = True
            return "restore failed (%s) - starting STOPPED" % exc

    def attach(self, conn):
        if self.restore_failed:                         # empty database: do not trade, do not replace the pinned backup
            set_state(conn, "halted", "1")
            set_state(conn, "halt_reason", "restore_failed")
            set_state(conn, "backup_hold", "1")
        if self.restored_msg_id:
            set_state(conn, "backup_msg_id", self.restored_msg_id)

    def due(self, every=10800, retry=600):
        if not self.enabled:
            return False
        if self.last_try is not None and time.time() - self.last_try < retry:
            return False
        return self.last_ok is None or time.time() - self.last_ok >= every

    def _history(self, conn):
        """Upload the history parts that changed. Returns (bar parts, rejected parts, problem)."""
        stored = json.loads(get_state(conn, "history_parts", "[]") or "[]")
        kept = json.loads(get_state(conn, "rejected_parts", "[]") or "[]")
        source = conn.execute("PRAGMA database_list").fetchone()[2]
        if not source:
            return stored, kept, ""
        path = history_path(source)
        signature = manifest.history_signature(path)
        if signature is None or signature == get_state(conn, "history_signature", ""):
            return stored, kept, ""
        old = {p["name"]: p for p in stored + kept}

        def upload(chunks):
            parts = []
            for name, text, rows in chunks:
                sha = hashlib.sha256(text).hexdigest()
                if old.get(name, {}).get("sha256") != sha:
                    packed = gzip.compress(text, 6, mtime=0)
                    if len(packed) > RESTORE_LIMIT:
                        raise ExchangeError("history part %s is too large" % name)
                    msg = self.api.send_document(self.chat_id, "astra-%s.gz" % name, packed, "ASTRA candle history - keep")
                    old[name] = {"name": name, "sha256": sha, "rows": rows, "file_id": msg["document"]["file_id"]}
                parts.append(old[name])
            return parts

        try:
            manifest.merge_rejected(self.api, kept, path)
            signature = manifest.history_signature(path)
            parts = upload(manifest.history_chunks(path))
            rejected = upload(manifest.rejected_chunks(path))
        except (ExchangeError, KeyError) as exc:
            return stored, kept, "candle history not backed up: %s" % exc     # the last complete set stays in use
        h = connect_history(path)
        manifest.set_mark(h, rejected)
        h.close()
        set_state(conn, "history_parts", json.dumps(parts))
        set_state(conn, "rejected_parts", json.dumps(rejected))
        set_state(conn, "history_signature", signature)
        return parts, rejected, ""

    def backup(self, conn, reason="scheduled"):
        if not self.enabled:
            return False
        self.last_try = time.time()
        if get_state(conn, "backup_hold") == "1":
            self.last_error = "backups are held after a failed restore; /resume releases them"
            return False
        try:
            parts, rejected, problem = self._history(conn)
            data = snapshot_bytes(conn, parts, rejected)
            name = "astra-backup-%s.db" % time.strftime("%Y%m%d-%H%M", time.gmtime())
            if len(data) > COMPRESS_ABOVE:
                data, name = gzip.compress(data, 6), name + ".gz"
            if len(data) > WARN_ABOVE and time.time() - float(get_state(conn, "backup_size_warned", "0")) > 86400:
                set_state(conn, "backup_size_warned", str(time.time()))
                self.api.call("sendMessage", chat_id=self.chat_id, text="WARNING: the backup is %.0f MB; above %.1f MB it "
                              "cannot be restored." % (len(data) / 1e6, RESTORE_LIMIT / 1e6))
            if len(data) > RESTORE_LIMIT:                     # never replace a restorable copy with one that is not
                self.last_error = "the backup is too large to restore; the previous pinned copy was kept"
                log.warning(self.last_error)
                return False
            msg = self.api.send_document(self.chat_id, name, data, "ASTRA_BACKUP (%s)" % reason)
            new_id = msg["message_id"]
            prev = get_state(conn, "backup_msg_id")
            older = get_state(conn, "backup_prev_msg_id")
            self.api.call("pinChatMessage", chat_id=self.chat_id, message_id=new_id, disable_notification=True)
            set_state(conn, "backup_msg_id", new_id)
            if prev and str(prev) != str(new_id):
                try:
                    self.api.call("unpinChatMessage", chat_id=self.chat_id, message_id=int(prev))
                    set_state(conn, "backup_prev_msg_id", prev)
                    if older and str(older) != str(new_id):
                        self.api.call("deleteMessage", chat_id=self.chat_id, message_id=int(older))
                except (ExchangeError, ValueError):
                    pass
            self.last_ok, self.last_error = time.time(), problem
            return True
        except ExchangeError as exc:
            self.last_error = str(exc)
            log.warning("backup failed: %s", exc)
            return False
