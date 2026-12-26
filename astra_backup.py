"""Layer 7b: survive free-host restarts. The database is sent to your Telegram chat and pinned;
on a fresh start with no database, the pinned copy is downloaded and restored."""
import gzip
import logging
import os
import sqlite3
import tempfile
import time

from astra_db import get_state, set_state
from astra_exchange import ExchangeError

log = logging.getLogger("astra")
COMPRESS_ABOVE = 8_000_000       # Telegram bots can only download 20 MB, so large databases are compressed
WARN_ABOVE = 16_000_000
REQUIRED_TABLES = {"signals", "trades", "equity_snapshots", "runtime_state"}


def snapshot_bytes(conn):
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        dest = sqlite3.connect(path)
        conn.backup(dest)
        dest.close()
        with open(path, "rb") as f:
            return f.read()
    finally:
        os.remove(path)


def valid_db_bytes(data):
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        with open(path, "wb") as f:
            f.write(data)
        c = sqlite3.connect(path)
        try:
            names = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            ok = c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        finally:
            c.close()
        return ok and REQUIRED_TABLES <= names
    except sqlite3.DatabaseError:
        return False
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
            data = self.api.download_file(doc["file_id"])
            if data[:2] == b"\x1f\x8b":
                try:
                    data = gzip.decompress(data)
                except (OSError, EOFError):
                    data = b""                       # fails validation below, so Astra starts STOPPED
            if not valid_db_bytes(data):
                self.restore_failed = True
                return "backup found but it failed validation - starting STOPPED"
            folder = os.path.dirname(db_path)
            if folder:
                os.makedirs(folder, exist_ok=True)
            with open(db_path, "wb") as f:
                f.write(data)
            self.restored_msg_id = pinned.get("message_id")
            return "restored from your pinned Telegram backup"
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

    def backup(self, conn, reason="scheduled"):
        if not self.enabled:
            return False
        self.last_try = time.time()
        if get_state(conn, "backup_hold") == "1":
            self.last_error = "backups are held after a failed restore; /resume releases them"
            return False
        try:
            data = snapshot_bytes(conn)
            name = "astra-backup-%s.db" % time.strftime("%Y%m%d-%H%M", time.gmtime())
            if len(data) > COMPRESS_ABOVE:
                data, name = gzip.compress(data, 6), name + ".gz"
            if len(data) > WARN_ABOVE and time.time() - float(get_state(conn, "backup_size_warned", "0")) > 86400:
                set_state(conn, "backup_size_warned", str(time.time()))
                self.api.call("sendMessage", chat_id=self.chat_id, text="WARNING: the backup is %.0f MB. Above 20 MB it can "
                              "no longer be restored automatically. Download the latest backup file and ask for help." % (len(data) / 1e6))
            msg = self.api.send_document(self.chat_id, name, data, "ASTRA_BACKUP (%s)" % reason)
            new_id = msg["message_id"]
            prev = get_state(conn, "backup_msg_id")
            self.api.call("pinChatMessage", chat_id=self.chat_id, message_id=new_id, disable_notification=True)
            set_state(conn, "backup_msg_id", new_id)
            if prev and str(prev) != str(new_id):
                try:
                    self.api.call("unpinChatMessage", chat_id=self.chat_id, message_id=int(prev))
                    self.api.call("deleteMessage", chat_id=self.chat_id, message_id=int(prev))
                except (ExchangeError, ValueError):
                    pass
            self.last_ok, self.last_error = time.time(), ""
            return True
        except ExchangeError as exc:
            self.last_error = str(exc)
            log.warning("backup failed: %s", exc)
            return False
