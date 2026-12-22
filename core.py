"""Data layer. Every rule about money, stock and who-may-touch-what lives here.
All methods are synchronous, so one call can never interleave with another."""
import re
import sqlite3
import time
from contextlib import contextmanager

CODE_RE = re.compile(r"^[A-Z0-9]{12}$")
MAX_QTY = 50

SCHEMA = """
CREATE TABLE IF NOT EXISTS sellers(
  id INTEGER PRIMARY KEY, tg_id INTEGER UNIQUE, name TEXT NOT NULL, price INTEGER NOT NULL DEFAULT 0,
  upi_id TEXT, qr_file_id TEXT, auto_on INTEGER NOT NULL DEFAULT 0, manual_on INTEGER NOT NULL DEFAULT 1,
  is_open INTEGER NOT NULL DEFAULT 1, rzp_key TEXT, rzp_secret TEXT, fails INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, username TEXT, name TEXT, joined INTEGER, banned INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS orders(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, seller_id INTEGER, qty INTEGER,
  unit_price INTEGER, total INTEGER, wallet_used INTEGER, due INTEGER, method TEXT, status TEXT,
  gw_kind TEXT, gw_id TEXT, utr TEXT, proof TEXT, note TEXT, created INTEGER, expires INTEGER, done INTEGER);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_order ON orders(user_id) WHERE status IN ('awaiting','review');
CREATE UNIQUE INDEX IF NOT EXISTS utr_once ON orders(utr)
  WHERE utr IS NOT NULL AND status IN ('awaiting','review','delivered');
CREATE TABLE IF NOT EXISTS codes(
  id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT UNIQUE NOT NULL, seller_id INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'available', order_id INTEGER, added INTEGER, added_by INTEGER);
CREATE INDEX IF NOT EXISTS codes_stock ON codes(seller_id, status);
CREATE TABLE IF NOT EXISTS ledger(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, seller_id INTEGER, amount INTEGER,
  reason TEXT, order_id INTEGER, actor INTEGER, at INTEGER);
CREATE TABLE IF NOT EXISTS claims(
  id INTEGER PRIMARY KEY AUTOINCREMENT, code_id INTEGER UNIQUE, order_id INTEGER, user_id INTEGER,
  seller_id INTEGER, note TEXT, photo TEXT, status TEXT DEFAULT 'open', at INTEGER, decided_by INTEGER);
CREATE TABLE IF NOT EXISTS audit(
  id INTEGER PRIMARY KEY AUTOINCREMENT, actor INTEGER, seller_id INTEGER, action TEXT, detail TEXT, at INTEGER);
CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY AUTOINCREMENT, chat TEXT UNIQUE, url TEXT);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
INSERT OR IGNORE INTO sellers(id,name) VALUES(1,'Seller A'),(2,'Seller B');
"""


class Err(Exception):
    """A message that is safe to show to the person."""


def now() -> int:
    return int(time.time())


class Store:
    def __init__(self, path: str, owner_id: int, fernet):
        self.path, self.owner_id, self.fernet = path, owner_id, fernet
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    # ---------- basics ----------
    @contextmanager
    def tx(self):
        if self.db.in_transaction:
            yield
            return
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.execute("COMMIT")
        except BaseException:
            self.db.execute("ROLLBACK")
            raise

    def one(self, sql, *args):
        return self.db.execute(sql, args).fetchone()

    def all(self, sql, *args):
        return self.db.execute(sql, args).fetchall()

    def val(self, sql, *args):
        row = self.one(sql, *args)
        return row[0] if row else None

    def run(self, sql, *args):
        return self.db.execute(sql, args)

    def audit(self, actor, sid, action, detail=""):
        self.run("INSERT INTO audit(actor,seller_id,action,detail,at) VALUES(?,?,?,?,?)",
                 actor, sid, action, str(detail)[:500], now())

    def setting(self, key, default=""):
        value = self.val("SELECT value FROM settings WHERE key=?", key)
        return default if value is None else value

    def set_setting(self, key, value):
        self.run("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 key, str(value))

    # ---------- people and permissions ----------
    def seller(self, sid):
        row = self.one("SELECT * FROM sellers WHERE id=?", sid)
        if not row:
            raise Err("Unknown seller.")
        return row

    def sellers(self):
        return self.all("SELECT * FROM sellers ORDER BY id")

    def seller_of(self, uid):
        return self.val("SELECT id FROM sellers WHERE tg_id=?", uid)

    def is_staff(self, uid):
        return uid == self.owner_id or self.seller_of(uid) is not None

    def can_manage(self, uid, sid):
        return uid == self.owner_id or (sid is not None and self.seller_of(uid) == sid)

    def require(self, uid, sid):
        if not self.can_manage(uid, sid):
            raise Err("⛔ Not allowed.")

    def require_owner(self, uid):
        if uid != self.owner_id:
            raise Err("⛔ Not allowed.")

    def upsert_user(self, uid, username, name):
        self.run("""INSERT INTO users(id,username,name,joined) VALUES(?,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET username=excluded.username,name=excluded.name""",
                 uid, username, name, now())
        return self.one("SELECT * FROM users WHERE id=?", uid)

    def assign_seller(self, actor, sid, tg_id):
        self.require_owner(actor)
        other = self.seller_of(tg_id)
        if other not in (None, sid):
            raise Err("That ID is already the other seller.")
        old = self.seller(sid)["tg_id"]
        with self.tx():
            if old and old != tg_id:
                if self.val("SELECT COUNT(*) FROM orders WHERE seller_id=? AND status IN ('awaiting','review')", sid):
                    raise Err("Finish or reject this seller's open orders first.")
                self.run("UPDATE sellers SET upi_id=NULL,qr_file_id=NULL,rzp_key=NULL,rzp_secret=NULL,"
                         "auto_on=0,fails=0 WHERE id=?", sid)
            self.run("UPDATE sellers SET tg_id=? WHERE id=?", tg_id, sid)
        self.audit(actor, sid, "assign_seller", tg_id)

    def update_seller(self, actor, sid, **fields):
        self.require(actor, sid)
        allowed = {"name", "price", "upi_id", "qr_file_id", "auto_on", "manual_on", "is_open",
                   "rzp_key", "rzp_secret", "fails"}
        assert set(fields) <= allowed
        cols = ",".join(f"{k}=?" for k in fields)
        self.run(f"UPDATE sellers SET {cols} WHERE id=?", *fields.values(), sid)
        shown = {k: ("***" if k == "rzp_secret" else v) for k, v in fields.items()}
        self.audit(actor, sid, "update_seller", shown)

    def set_keys(self, actor, sid, key_id, secret):
        self.update_seller(actor, sid, rzp_key=key_id, rzp_secret=self.fernet.encrypt(secret.encode()).decode(),
                           fails=0)

    def secret(self, sid):
        enc = self.seller(sid)["rzp_secret"]
        return self.fernet.decrypt(enc.encode()).decode() if enc else None

    # ---------- stock ----------
    @staticmethod
    def parse_codes(text):
        good, bad = [], []
        for line in text.replace("\ufeff", "").splitlines():
            item = line.strip().strip("`'\" ").upper()
            if item:
                (good if CODE_RE.match(item) else bad).append(item)
        return good, bad

    def add_codes(self, actor, sid, text):
        self.require(actor, sid)
        good, bad = self.parse_codes(text)
        added, dup, foreign = 0, 0, 0
        with self.tx():
            for code in good:
                row = self.one("SELECT * FROM codes WHERE code=?", code)
                if not row:
                    self.run("INSERT INTO codes(code,seller_id,added,added_by) VALUES(?,?,?,?)",
                             code, sid, now(), actor)
                    added += 1
                elif row["seller_id"] == sid and row["status"] == "removed":
                    self.run("UPDATE codes SET status='available',added=?,added_by=? WHERE id=?",
                             now(), actor, row["id"])
                    added += 1
                else:
                    dup += 1
                    foreign += row["seller_id"] != sid
            self.audit(actor, sid, "add_codes", f"added={added} dup={dup} other_seller={foreign} bad={len(bad)}")
        return {"added": added, "dup": dup, "bad": len(bad), "foreign": foreign}

    def remove_codes(self, actor, sid, text):
        self.require(actor, sid)
        good, bad = self.parse_codes(text)
        removed = 0
        with self.tx():
            for code in good:
                removed += self.run("UPDATE codes SET status='removed' WHERE code=? AND seller_id=? "
                                    "AND status='available'", code, sid).rowcount
            self.audit(actor, sid, "remove_codes", removed)
        return removed, len(good) + len(bad) - removed

    def remove_all(self, actor, sid):
        self.require(actor, sid)
        n = self.run("UPDATE codes SET status='removed' WHERE seller_id=? AND status='available'", sid).rowcount
        self.audit(actor, sid, "remove_all", n)
        return n

    def edit_code(self, actor, sid, old, new):
        self.require(actor, sid)
        old, new = old.upper(), new.upper()
        if not CODE_RE.match(new):
            raise Err("The new code must be 12 letters or digits.")
        with self.tx():
            if self.one("SELECT 1 FROM codes WHERE code=?", new):
                raise Err("The new code already exists.")
            cur = self.run("UPDATE codes SET code=? WHERE code=? AND seller_id=? AND status='available'",
                           new, old, sid)
            if not cur.rowcount:
                raise Err("The old code isn't in your unsold stock.")
            self.audit(actor, sid, "edit_code", f"{old} -> {new}")

    def stock(self, sid):
        return self.val("SELECT COUNT(*) FROM codes WHERE seller_id=? AND status='available'", sid)

    def codes_of_order(self, oid):
        return self.all("SELECT * FROM codes WHERE order_id=? AND status='sold' ORDER BY id", oid)

    # ---------- wallet ----------
    def balance(self, uid, sid):
        return self.val("SELECT COALESCE(SUM(amount),0) FROM ledger WHERE user_id=? AND seller_id=?", uid, sid)

    def _ledger(self, uid, sid, amount, reason, oid, actor):
        if amount:
            self.run("INSERT INTO ledger(user_id,seller_id,amount,reason,order_id,actor,at) "
                     "VALUES(?,?,?,?,?,?,?)", uid, sid, amount, reason, oid, actor, now())

    def is_customer(self, uid, sid):
        return bool(self.one("SELECT 1 FROM orders WHERE user_id=? AND seller_id=? AND status='delivered'",
                             uid, sid))

    def adjust_wallet(self, actor, sid, uid, amount, reason="adjustment"):
        self.require(actor, sid)
        with self.tx():
            if actor != self.owner_id and not self.is_customer(uid, sid):
                raise Err("This person hasn't bought from this seller.")
            if self.balance(uid, sid) + amount < 0:
                raise Err("That would make the wallet negative.")
            self._ledger(uid, sid, amount, reason, None, actor)
            self.audit(actor, sid, "wallet", f"user={uid} paise={amount}")

    # ---------- orders ----------
    def order(self, oid, sid=None, uid=None):
        row = self.one("SELECT * FROM orders WHERE id=?", oid)
        if not row or (sid is not None and row["seller_id"] != sid) or (uid is not None and row["user_id"] != uid):
            raise Err("Order not found.")
        return row

    def open_order(self, uid):
        return self.one("SELECT * FROM orders WHERE user_id=? AND status IN ('awaiting','review')", uid)

    def quote(self, uid, sid, qty):
        s = self.seller(sid)
        if not s["is_open"] or s["price"] <= 0:
            raise Err("This shop is closed right now.")
        if not 1 <= qty <= MAX_QTY:
            raise Err(f"Choose 1 to {MAX_QTY} codes.")
        if self.stock(sid) < qty:
            raise Err(f"Only {self.stock(sid)} in stock.")
        total = s["price"] * qty
        wallet = min(self.balance(uid, sid), total)
        return {"price": s["price"], "total": total, "wallet": wallet, "due": total - wallet}

    def create_order(self, uid, sid, qty, method, expected_price=None, ttl=900):
        with self.tx():
            if self.open_order(uid):
                raise Err("Finish or cancel your open order first.")
            q = self.quote(uid, sid, qty)
            s = self.seller(sid)
            if expected_price is not None and expected_price != q["price"]:
                raise Err("The price just changed. Please check again.")
            if q["due"] == 0:
                method = "wallet"
            elif method not in ("auto", "manual"):
                raise Err("Choose a payment method.")
            elif not s[f"{method}_on"]:
                raise Err("That payment method is off right now.")
            oid = self.run(
                "INSERT INTO orders(user_id,seller_id,qty,unit_price,total,wallet_used,due,method,status,"
                "created,expires) VALUES(?,?,?,?,?,?,?,?,'awaiting',?,?)",
                uid, sid, qty, q["price"], q["total"], q["wallet"], q["due"], method, now(), now() + ttl).lastrowid
            self.run("UPDATE codes SET status='reserved',order_id=? WHERE id IN (SELECT id FROM codes "
                     "WHERE seller_id=? AND status='available' ORDER BY id LIMIT ?)", oid, sid, qty)
            self._ledger(uid, sid, -q["wallet"], "purchase", oid, uid)
            if method == "wallet":
                self.finalize(oid, uid)
        return self.order(oid)

    def finalize(self, oid, actor):
        """Turn reserved codes into sold ones. Returns False if the order was already closed."""
        with self.tx():
            cur = self.run("UPDATE orders SET status='delivered',done=? WHERE id=? "
                           "AND status IN ('awaiting','review')", now(), oid)
            if not cur.rowcount:
                return False
            self.run("UPDATE codes SET status='sold' WHERE order_id=? AND status='reserved'", oid)
            self.audit(actor, self.order(oid)["seller_id"], "delivered", oid)
            return True

    def release(self, oid, status, actor, only=("awaiting", "review")):
        with self.tx():
            o = self.order(oid)
            if o["status"] not in only:
                return False
            self.run("UPDATE orders SET status=?,done=? WHERE id=?", status, now(), oid)
            self.run("UPDATE codes SET status='available',order_id=NULL WHERE order_id=? AND status='reserved'", oid)
            self._ledger(o["user_id"], o["seller_id"], o["wallet_used"], f"order {status}", oid, actor)
            self.audit(actor, o["seller_id"], status, oid)
            return True

    def to_manual(self, oid, ttl=900):
        return bool(self.run("UPDATE orders SET method='manual',gw_kind=NULL,gw_id=NULL,expires=? "
                             "WHERE id=? AND status='awaiting'", now() + ttl, oid).rowcount)

    def set_gateway(self, oid, kind, gid):
        return bool(self.run("UPDATE orders SET gw_kind=?,gw_id=? WHERE id=? AND status='awaiting'",
                             kind, gid, oid).rowcount)

    def hold_for_review(self, oid):
        """A UTR was sent but no screenshot: keep the order for the seller instead of expiring it."""
        return bool(self.run("UPDATE orders SET status='review' WHERE id=? AND status='awaiting' "
                             "AND method='manual' AND utr IS NOT NULL", oid).rowcount)

    def set_utr(self, uid, utr):
        o = self.open_order(uid)
        if not o or o["method"] != "manual" or o["status"] != "awaiting":
            raise Err("No manual payment is waiting.")
        try:
            self.run("UPDATE orders SET utr=?,expires=MAX(expires,?) WHERE id=?", utr, now() + 600, o["id"])
        except sqlite3.IntegrityError:
            raise Err("That UTR was already used. Check the number and send it again.")
        return o["id"]

    def set_proof(self, uid, file_id):
        o = self.open_order(uid)
        if not o or o["method"] != "manual" or o["status"] != "awaiting":
            raise Err("No manual payment is waiting.")
        if not o["utr"]:
            raise Err("First send the 12-digit UTR number as text.")
        self.run("UPDATE orders SET proof=?,status='review' WHERE id=?", file_id, o["id"])
        return o["id"]

    def decide_order(self, actor, sid, oid, approve):
        self.require(actor, sid)
        o = self.order(oid, sid=sid)
        ok_state = o["status"] == "review" or (o["status"] == "awaiting" and o["method"] == "auto")
        if not ok_state:
            raise Err(f"Order #{oid} is {o['status']}; nothing to do.")
        if approve:
            self.finalize(oid, actor)
        else:
            self.release(oid, "rejected", actor)
        return self.order(oid)

    # ---------- bad-code claims ----------
    def open_claim(self, uid, code_id, note, photo):
        code = self.one("SELECT c.*,o.user_id FROM codes c JOIN orders o ON o.id=c.order_id "
                        "WHERE c.id=? AND c.status='sold'", code_id)
        if not code or code["user_id"] != uid:
            raise Err("That code isn't yours.")
        try:
            return self.run("INSERT INTO claims(code_id,order_id,user_id,seller_id,note,photo,at) "
                            "VALUES(?,?,?,?,?,?,?)", code_id, code["order_id"], uid, code["seller_id"],
                            (note or "")[:500], photo, now()).lastrowid
        except sqlite3.IntegrityError:
            raise Err("This code was already reported.")

    def claim(self, cid, sid=None):
        row = self.one("SELECT cl.*,c.code,o.unit_price FROM claims cl JOIN codes c ON c.id=cl.code_id "
                       "JOIN orders o ON o.id=cl.order_id WHERE cl.id=?", cid)
        if not row or (sid is not None and row["seller_id"] != sid):
            raise Err("Report not found.")
        return row

    def decide_claim(self, actor, sid, cid, action):
        self.require(actor, sid)
        with self.tx():
            cl = self.claim(cid, sid=sid)
            owner_override = cl["status"] == "rejected" and actor == self.owner_id and action != "reject"
            if cl["status"] != "open" and not owner_override:
                raise Err(f"Already {cl['status']}.")
            new_code = None
            if action == "refund":
                self._ledger(cl["user_id"], sid, cl["unit_price"], "bad code refund", cl["order_id"], actor)
                status = "refunded"
            elif action == "replace":
                row = self.one("SELECT * FROM codes WHERE seller_id=? AND status='available' ORDER BY id", sid)
                if not row:
                    raise Err("No stock left to replace with. Refund instead.")
                self.run("UPDATE codes SET status='sold',order_id=? WHERE id=?", cl["order_id"], row["id"])
                new_code, status = row["code"], "replaced"
            elif action == "reject":
                status = "rejected"
            else:
                raise Err("Unknown action.")
            self.run("UPDATE claims SET status=?,decided_by=? WHERE id=?", status, actor, cid)
            self.audit(actor, sid, f"claim_{status}", cid)
        return self.claim(cid), new_code

    def stats(self, sid):
        day = now() - 86400
        q = self.val
        return {
            "stock": self.stock(sid),
            "sold": q("SELECT COUNT(*) FROM codes WHERE seller_id=? AND status='sold'", sid),
            "sales24": q("SELECT COALESCE(SUM(due),0) FROM orders WHERE seller_id=? AND status='delivered' "
                         "AND done>?", sid, day),
            "sales": q("SELECT COALESCE(SUM(due),0) FROM orders WHERE seller_id=? AND status='delivered'", sid),
            "pending": q("SELECT COUNT(*) FROM orders WHERE seller_id=? AND status='review'", sid),
            "claims": q("SELECT COUNT(*) FROM claims WHERE seller_id=? AND status='open'", sid),
            "wallets": q("SELECT COALESCE(SUM(amount),0) FROM ledger WHERE seller_id=?", sid),
        }
