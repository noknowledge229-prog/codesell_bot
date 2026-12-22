"""Payment engine: connects orders, gateway, delivery and staff alerts."""
import asyncio
import logging
import math

from aiogram.exceptions import TelegramAPIError
from aiogram.types import BufferedInputFile

import gateway
from core import now
from ui import BLUE, EFFECT_PARTY, GREEN, RED, Card, animate, btn, card, drop, esc, kb, rs, safe_send

log = logging.getLogger("flow")
AUTO_TTL = 17 * 60  # Razorpay links need at least 15 minutes


LIVE: dict = {}  # order id -> payment message whose countdown is running
ENDED = {"delivered": "✅ <b>Paid and delivered</b>", "review": "🔎 <b>Waiting for the seller to check</b>",
         "expired": "⌛ <b>Expired</b>", "cancelled": "❌ <b>Cancelled</b>", "rejected": "🚫 <b>Not confirmed</b>"}


def timer(left, total):
    share = max(0, min(1, left / total))
    block = "🟩" if share > 0.5 else "🟨" if share > 0.2 else "🟥"
    filled = math.ceil(share * 10)
    return f"⏳ <b>{left // 60:02d}:{left % 60:02d}</b>\n{block * filled}{'⬜' * (10 - filled)}"


async def send_timed(bot, o, text, markup, total, photo=None):
    body = Card(f"{text}\n\n{timer(max(0, o['expires'] - now()), total)}")
    body.art = getattr(text, "art", None)
    msg = await safe_send(bot, o["user_id"], body, markup, photo=photo)
    if msg:
        LIVE[o["id"]] = (msg, str(text), markup, total)


async def refresh_timers(db):
    for oid, (msg, text, markup, total) in list(LIVE.items()):
        o = db.order(oid)
        if o["status"] == "awaiting":
            body, keys = f"{text}\n\n{timer(max(0, o['expires'] - now()), total)}", markup
        else:
            body, keys = f"{text}\n\n{ENDED[o['status']]}", None
            LIVE.pop(oid, None)
        try:
            if getattr(msg, "text", None):
                await msg.edit_text(body, reply_markup=keys)
            else:
                await msg.edit_caption(caption=body, reply_markup=keys)
        except (TelegramAPIError, AttributeError) as e:
            if "not modified" not in str(e):
                LIVE.pop(oid, None)  # the message was deleted


def client_for(db, sid):
    s = db.seller(sid)
    if not s["rzp_key"] or not s["rzp_secret"]:
        return None
    return gateway.Razorpay(s["rzp_key"], db.secret(sid))


def who(db, uid):
    u = db.one("SELECT * FROM users WHERE id=?", uid)
    if not u:
        return f"<code>{uid}</code>"
    tag = f"@{u['username']}" if u["username"] else esc(u["name"] or "user")
    return f"{tag} (<code>{uid}</code>)"


async def alert_staff(bot, db, sid, text, markup=None, photo=None):
    for chat in dict.fromkeys([db.seller(sid)["tg_id"], db.owner_id]):
        if chat:
            await safe_send(bot, chat, text, markup, photo)


async def deliver(bot, db, oid):
    """Tell buyer and staff about an order that is already marked delivered."""
    o = db.order(oid)
    codes = [c["code"] for c in db.codes_of_order(oid)]
    reveal = ["\n".join(f"🔒 <code>{c[:n]}{'•' * (12 - n)}</code>" for c in codes[:5]) for n in (0, 4, 8, 12)]
    await drop(await animate(bot, o["user_id"], "Unlocking your codes", reveal))
    rows = [[btn(f"📋 Copy {c}", color=BLUE, copy=c)] for c in codes[:5]]
    if len(codes) > 1:
        joined = "\n".join(codes)
        if len(joined) <= 256:
            rows.append([btn("📋 Copy all", color=GREEN, copy=joined)])
    rows.append([btn("⚠️ Code not working", f"b:claim:{oid}", RED), btn("🏠 Home", "b:new", BLUE)])
    await safe_send(bot, o["user_id"], "🎉")  # Telegram plays a lone emoji as a big animation
    if len(codes) > 10:
        try:
            await bot.send_document(o["user_id"], BufferedInputFile("\n".join(codes).encode(), f"order-{oid}.txt"))
        except TelegramAPIError as e:
            log.warning("code file for #%s: %s", oid, e)
    await safe_send(bot, o["user_id"], card(
        f"🎉 Order #{oid} delivered", *[f"🎟 <code>{c}</code>" for c in codes],
        "", "<i>Tap a code to copy it.</i>", art="done"), kb(*rows), effect=EFFECT_PARTY)
    await alert_staff(bot, db, o["seller_id"], card(
        f"💰 Sale #{oid} · {esc(db.seller(o['seller_id'])['name'])}", f"Buyer: {who(db, o['user_id'])}",
        f"Codes: {o['qty']} · Paid: {rs(o['due'])} · Wallet: {rs(o['wallet_used'])}",
        f"Method: {o['method']}", f"Stock left: {db.stock(o['seller_id'])}"))


def manual_screen(db, o):
    s = db.seller(o["seller_id"])
    lines = [f"Seller: <b>{esc(s['name'])}</b>", f"Pay exactly: <b>{rs(o['due'])}</b>"]
    if s["upi_id"]:
        lines.append(f"UPI ID: <code>{esc(s['upi_id'])}</code>")
    lines += ["", "1️⃣ Pay with any UPI app", "2️⃣ Send the <b>12-digit UTR</b> here",
              "3️⃣ Send the payment <b>screenshot</b>"]
    rows = []
    if s["upi_id"]:
        rows.append([btn("📋 Copy UPI ID", color=BLUE, copy=s["upi_id"])])
    rows.append([btn("❌ Cancel order", f"b:cancel:{o['id']}", RED)])
    return card(f"🧾 Order #{o['id']} · manual payment", *lines, art="pay"), kb(*rows), s["qr_file_id"]


async def send_manual(bot, db, o):
    text, markup, qr = manual_screen(db, o)
    await send_timed(bot, o, text, markup, 900, photo=qr)


async def gateway_failed(bot, db, sid, error):
    s = db.seller(sid)
    fails = s["fails"] + 1
    off = fails >= 3 and s["auto_on"]
    db.update_seller(db.owner_id, sid, fails=fails, **({"auto_on": 0} if off else {}))
    note = "\nAuto payment is now <b>OFF</b>. Fix the keys and switch it on in the panel." if off else ""
    await alert_staff(bot, db, sid, f"⚠️ {esc(s['name'])}: gateway error: {esc(str(error))[:200]}{note}")


async def start_auto(bot, db, oid):
    o = db.order(oid)
    sid = o["seller_id"]
    client = client_for(db, sid)
    try:
        if not client:
            raise gateway.GatewayError("no API keys saved")
        ref = f"o{oid}-{now()}"
        pay = await client.create(o["due"], ref, f"Order {oid}", now() + AUTO_TTL + 120)
    except gateway.GatewayError as e:
        await gateway_failed(bot, db, sid, e)
        if db.seller(sid)["manual_on"] and db.to_manual(oid):
            await safe_send(bot, o["user_id"], "⚠️ Instant payment is unavailable. Switched to manual payment.")
            await send_manual(bot, db, db.order(oid))
        elif db.release(oid, "cancelled", db.owner_id, only=("awaiting",)):
            await safe_send(bot, o["user_id"], "⚠️ Payment is unavailable right now. Your order was cancelled.")
        return
    if not db.set_gateway(oid, pay["kind"], pay["id"]):
        try:  # the buyer cancelled while we were creating the QR
            await client.close(pay["kind"], pay["id"])
        except gateway.GatewayError:
            pass
        return
    db.update_seller(db.owner_id, sid, fails=0)
    text = card(f"⚡ Order #{oid} · instant payment", f"Pay exactly: <b>{rs(o['due'])}</b>",
                "Codes arrive automatically after payment.", art="pay")
    rows = [[btn("🔄 I've paid, check now", f"b:check:{oid}", GREEN)],
            [btn("❌ Cancel order", f"b:cancel:{oid}", RED)]]
    photo = None
    if pay["kind"] == "qr":
        data = await client.download(pay["url"])
        photo = BufferedInputFile(data, "qr.png") if data else None
    if not photo:
        rows.insert(0, [btn(f"💳 Pay {rs(o['due'])}", url=pay["url"], color=BLUE)])
    await send_timed(bot, db.order(oid), text, kb(*rows), AUTO_TTL, photo=photo)


async def check_paid(bot, db, oid) -> bool:
    o = db.order(oid)
    if o["status"] != "awaiting" or not o["gw_id"]:
        return o["status"] == "delivered"
    client = client_for(db, o["seller_id"])
    if not client:
        return False
    try:
        state = await client.state(o["gw_kind"], o["gw_id"], o["due"])
    except gateway.GatewayError as e:
        log.warning("check #%s: %s", oid, e)
        return False
    if state == "paid" and db.finalize(oid, db.owner_id):
        await deliver(bot, db, oid)
    return state == "paid"


async def stop_order(bot, db, oid, status, actor) -> str:
    """Cancel or expire. Stock is only freed once the gateway confirms it can't be paid."""
    o = db.order(oid)
    if o["status"] != "awaiting":
        return o["status"]
    if o["method"] == "auto" and o["gw_id"]:
        client = client_for(db, o["seller_id"])
        try:
            if not client:
                raise gateway.GatewayError("keys removed")
            state = await client.state(o["gw_kind"], o["gw_id"], o["due"])
            if state == "open":
                await client.close(o["gw_kind"], o["gw_id"])
                state = await client.state(o["gw_kind"], o["gw_id"], o["due"])
        except gateway.GatewayError as e:
            log.warning("stop #%s: %s", oid, e)
            return "unknown"
        if state == "paid":
            if db.finalize(oid, db.owner_id):
                await deliver(bot, db, oid)
            return "delivered"
        if state != "dead":
            return "unknown"
    db.release(oid, status, actor, only=("awaiting",))
    return db.order(oid)["status"]


async def tick(bot, db):
    for o in db.all("SELECT * FROM orders WHERE status='awaiting'"):
        try:
            if now() >= o["expires"]:
                if db.hold_for_review(o["id"]):
                    sid, oid = o["seller_id"], o["id"]
                    await safe_send(bot, o["user_id"], f"🔎 Order #{oid} was sent to the seller with your UTR.")
                    await alert_staff(bot, db, sid, card(
                        f"🧾 Check payment · order #{oid} (no screenshot)", f"Buyer: {who(db, o['user_id'])}",
                        f"Amount: <b>{rs(o['due'])}</b>", f"UTR: <code>{o['utr']}</code>"),
                        kb([btn("✅ Approve", f"p:{sid}:ok:{oid}", GREEN), btn("❌ Reject", f"p:{sid}:no:{oid}", RED)]))
                elif await stop_order(bot, db, o["id"], "expired", db.owner_id) == "expired":
                    await safe_send(bot, o["user_id"], f"⌛ Order #{o['id']} expired. Nothing was delivered. "
                                    "If money left your account, contact the seller with your UTR.")
            elif o["method"] == "auto":
                await check_paid(bot, db, o["id"])
        except Exception:
            log.exception("order %s", o["id"])


async def late_payments(bot, db):
    """Money that arrives after an order closed goes to the buyer's wallet with that seller."""
    rows = db.all("SELECT * FROM orders WHERE method='auto' AND gw_id IS NOT NULL AND note IS NULL "
                  "AND status IN ('expired','cancelled','rejected') AND created>?", now() - 3600)
    for o in rows:
        client = client_for(db, o["seller_id"])
        try:
            if client and await client.state(o["gw_kind"], o["gw_id"], o["due"]) == "paid":
                with db.tx():
                    db.run("UPDATE orders SET note='late-credit' WHERE id=?", o["id"])
                    db.adjust_wallet(db.owner_id, o["seller_id"], o["user_id"], o["due"], "late payment")
                msg = f"Late payment for order #{o['id']}: {rs(o['due'])} added to wallet."
                await safe_send(bot, o["user_id"], "👛 " + msg)
                await alert_staff(bot, db, o["seller_id"], "👛 " + msg)
        except Exception:
            log.exception("late payment %s", o["id"])


async def worker(bot, db, every=8):
    n = 0
    while True:
        try:
            await tick(bot, db)
            await refresh_timers(db)
            n += 1
            if n % 8 == 0:
                await late_payments(bot, db)
        except Exception:
            log.exception("worker")  # keep checking payments whatever happens
        await asyncio.sleep(every)
