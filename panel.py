"""Seller panel. The owner uses the same screens for either seller."""
from decimal import Decimal

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import BufferedInputFile, CallbackQuery, Message

import flow
import gateway
from core import Err, Store
from ui import BLUE, GREEN, RED, btn, card, drop, esc, kb, react, rs, safe_send, show

router = Router()


class Panel(StatesGroup):
    value = State()


def money(text) -> int:
    """Rupees typed by a person -> paise."""
    try:
        value = Decimal(text.strip().replace("₹", "")) * 100
        if value != value.to_integral_value() or abs(value) > 10_000_000:
            raise Err("Use an amount like 90 or 90.50.")
        return int(value)
    except ArithmeticError:
        raise Err("Use an amount like 90 or 90.50.")


def dashboard(db: Store, uid, sid):
    s, st = db.seller(sid), db.stats(sid)
    text = card(f"🎛 {esc(s['name'])} panel", f"Shop: {'🟢 open' if s['is_open'] else '🔴 closed'}",
                f"Price: <b>{rs(s['price'])}</b>", f"Stock: <b>{st['stock']}</b> · Sold: {st['sold']}",
                f"Received, last 24h: <b>{rs(st['sales24'])}</b> · All time: {rs(st['sales'])}",
                f"Wallet credit owed: {rs(st['wallets'])}", art="seller")
    p = f"p:{sid}:"
    rows = [[btn("➕ Add codes", p + "ask:add", GREEN), btn("📦 Stock", p + "stock", BLUE)],
            [btn("➖ Remove codes", p + "ask:remove", RED), btn("✏️ Edit a code", p + "ask:edit", BLUE)],
            [btn("💵 Set price", p + "ask:price", GREEN), btn("💳 Payments", p + "pay", BLUE)],
            [btn(f"⏳ Pending ({st['pending']})", p + "pending", GREEN if st["pending"] else BLUE),
             btn(f"⚠️ Reports ({st['claims']})", p + "claims", RED if st["claims"] else BLUE)],
            [btn("👥 Customers", p + "cust", BLUE),
             btn("🔴 Close shop" if s["is_open"] else "🟢 Open shop", p + "open", RED if s["is_open"] else GREEN)],
            [btn("🔄 Refresh", p + "home", BLUE)]]
    if uid == db.owner_id:
        rows.append([btn("👑 Owner panel", "o:home", GREEN)])
    return text, kb(*rows)


@router.message(Command("panel"))
async def panel_cmd(m: Message, state: FSMContext, db: Store):
    await state.clear()
    sid = db.seller_of(m.from_user.id)
    if sid:
        return await show(m, *dashboard(db, m.from_user.id, sid))
    if m.from_user.id == db.owner_id:
        return await m.answer("Which seller?", reply_markup=kb(
            *[[btn(s["name"], f"p:{s['id']}:home", BLUE)] for s in db.sellers()]))
    await m.answer("Send /start to use the store.")


PROMPTS = {
    "add": "Send codes, one per line, or upload a <b>.txt</b> file.",
    "remove": "Send the unsold codes to remove, one per line, or a .txt file.",
    "edit": "Send: <code>OLDCODE NEWCODE</code>",
    "price": "Send the new price per code in rupees.",
    "upi": "Send your UPI ID.",
    "qr": "Send your manual-payment QR as a <b>photo</b>.",
    "keys": "Send: <code>KEY_ID KEY_SECRET</code>\nI delete your message right away.",
    "name": "Send the new shop name.",
    "credit": "Send an amount. <code>50</code> adds ₹50, <code>-20</code> removes ₹20.",
}


def pay_menu(db: Store, sid):
    s = db.seller(sid)
    p = f"p:{sid}:"
    on = lambda v: "🟢 ON" if v else "🔴 OFF"
    text = card("💳 Payments", f"UPI ID: <code>{esc(s['upi_id'] or 'not set')}</code>",
                f"Manual QR: {'saved ✅' if s['qr_file_id'] else 'not set'}",
                f"Razorpay key: <code>{esc(s['rzp_key'] or 'not set')}</code>",
                f"Secret: {'saved, hidden 🔒' if s['rzp_secret'] else 'not set'}",
                f"Instant: {on(s['auto_on'])} · Manual: {on(s['manual_on'])}", art="seller")
    return text, kb(
        [btn("🖼 Set QR", p + "ask:qr", BLUE), btn("🏦 Set UPI ID", p + "ask:upi", BLUE)],
        [btn("🔑 Set Razorpay keys", p + "ask:keys", GREEN), btn("🧪 Test keys", p + "test", BLUE)],
        [btn(f"⚡ Instant {on(s['auto_on'])}", p + "tauto", GREEN if s["auto_on"] else RED),
         btn(f"🧾 Manual {on(s['manual_on'])}", p + "tman", GREEN if s["manual_on"] else RED)],
        [btn("👁 Preview QR", p + "preview", BLUE), btn("✏️ Shop name", p + "ask:name", BLUE)],
        [btn("⬅️ Back", p + "home", RED)])


@router.callback_query(F.data.startswith("p:"))
async def panel(c: CallbackQuery, state: FSMContext, db: Store):
    _, sid, action, *args = c.data.split(":")
    sid, uid, arg = int(sid), c.from_user.id, args[0] if args else None
    db.require(uid, sid)  # the one gate for every seller screen
    await state.clear()
    p = f"p:{sid}:"
    back = [btn("⬅️ Back", p + "home", BLUE)]

    if action == "home":
        await show(c, *dashboard(db, uid, sid))
    elif action == "ask":
        await state.set_state(Panel.value)
        await state.update_data(sid=sid, kind=arg, target=args[1] if len(args) > 1 else None)
        await show(c, PROMPTS[arg], kb([btn("❌ Cancel", p + "home", RED)]))
    elif action == "stock":
        codes = [r["code"] for r in db.all(
            "SELECT code FROM codes WHERE seller_id=? AND status='available' ORDER BY id LIMIT 40", sid)]
        await show(c, card(f"📦 Stock: {db.stock(sid)}", *[f"<code>{x}</code>" for x in codes]),
                   kb([btn("⬇️ Export .txt", p + "export", GREEN), btn("🗑 Remove all", p + "wipe", RED)], back))
    elif action == "export":
        codes = [r["code"] for r in db.all(
            "SELECT code FROM codes WHERE seller_id=? AND status='available' ORDER BY id", sid)]
        if codes:
            await c.bot.send_document(uid, BufferedInputFile("\n".join(codes).encode(), "stock.txt"))
    elif action == "wipe":
        await show(c, f"Remove all {db.stock(sid)} unsold codes?",
                   kb([btn("Yes, remove", p + "wipeyes", RED), btn("No", p + "home", GREEN)]))
    elif action == "wipeyes":
        await show(c, f"🗑 Removed {db.remove_all(uid, sid)} codes.", kb(back))
    elif action == "open":
        db.update_seller(uid, sid, is_open=0 if db.seller(sid)["is_open"] else 1)
        await show(c, *dashboard(db, uid, sid))
    elif action == "pay":
        await show(c, *pay_menu(db, sid))
    elif action in ("tauto", "tman"):
        s = db.seller(sid)
        field = "auto_on" if action == "tauto" else "manual_on"
        if field == "auto_on" and not s[field] and not s["rzp_secret"]:
            raise Err("Save your Razorpay keys first.")
        db.update_seller(uid, sid, **{field: 0 if s[field] else 1, "fails": 0})
        await show(c, *pay_menu(db, sid))
    elif action == "test":
        client = flow.client_for(db, sid)
        if not client:
            raise Err("No keys saved.")
        try:
            await client.test()
        except gateway.GatewayError as e:
            raise Err(f"Keys failed: {str(e)[:150]}")
        return await c.answer("✅ Keys work.", show_alert=True)
    elif action == "preview":
        s = db.seller(sid)
        if not s["qr_file_id"]:
            raise Err("No QR saved.")
        await safe_send(c.bot, uid, f"Manual QR · {esc(s['name'])}", photo=s["qr_file_id"])
    elif action == "pending":
        rows = db.all("SELECT * FROM orders WHERE seller_id=? AND (status='review' OR "
                      "(status='awaiting' AND method='auto')) ORDER BY id LIMIT 20", sid)
        await show(c, card("⏳ Pending orders", "Tap to review." if rows else "Nothing waiting."),
                   kb(*[[btn(f"#{o['id']} · {rs(o['due'])} · {o['method']}", f"{p}o:{o['id']}", GREEN)]
                        for o in rows], back))
    elif action == "o":
        o = db.order(int(arg), sid=sid)
        await safe_send(c.bot, uid, card(f"Order #{o['id']} · {o['status']}", f"Buyer: {flow.who(db, o['user_id'])}",
                                         f"Amount: {rs(o['due'])}", f"UTR: <code>{o['utr'] or '-'}</code>"),
                        kb([btn("✅ Approve", f"{p}ok:{o['id']}", GREEN), btn("❌ Reject", f"{p}no:{o['id']}", RED)],
                           back), photo=o["proof"])
    elif action in ("ok", "no"):
        await decide(c, db, sid, int(arg), action == "ok")
    elif action == "claims":
        rows = db.all("SELECT cl.id,cl.status,c.code FROM claims cl JOIN codes c ON c.id=cl.code_id "
                      "WHERE cl.seller_id=? ORDER BY (cl.status='open') DESC, cl.id DESC LIMIT 20", sid)
        await show(c, card("⚠️ Bad code reports", "Tap to open." if rows else "No reports."),
                   kb(*[[btn(f"#{r['id']} · {r['code']} · {r['status']}", f"{p}c:{r['id']}",
                             RED if r["status"] == "open" else BLUE)] for r in rows], back))
    elif action == "c":
        cl = db.claim(int(arg), sid=sid)
        await safe_send(c.bot, uid, card(f"Report #{cl['id']} · {cl['status']}",
                                         f"Buyer: {flow.who(db, cl['user_id'])}", f"Code: <code>{cl['code']}</code>",
                                         f"Value: {rs(cl['unit_price'])}", f"Note: {esc(cl['note'])}"),
                        kb([btn("👛 Refund to wallet", f"{p}refund:{cl['id']}", GREEN)],
                           [btn("🔁 Replace code", f"{p}replace:{cl['id']}", BLUE),
                            btn("❌ Reject", f"{p}reject:{cl['id']}", RED)], back), photo=cl["photo"])
    elif action in ("refund", "replace", "reject"):
        cl, new = db.decide_claim(uid, sid, int(arg), action)
        msg = {"refunded": f"👛 {rs(cl['unit_price'])} added to your wallet.",
               "replaced": f"🔁 Your replacement code: <code>{new}</code>",
               "rejected": "❌ The seller rejected your report."}[cl["status"]]
        await safe_send(c.bot, cl["user_id"], f"Report #{cl['id']}: {msg}",
                        kb([btn("🏠 Home", "b:home", BLUE)]))
        await clear_buttons(c)
        await safe_send(c.bot, uid, f"Report #{cl['id']} {cl['status']}.", kb(back))
        if uid != db.owner_id:
            await safe_send(c.bot, db.owner_id, f"Report #{cl['id']} {cl['status']} by {flow.who(db, uid)}.")
    elif action == "cust":
        rows = db.all("SELECT u.id,u.username,u.name,COUNT(*) n FROM orders o JOIN users u ON u.id=o.user_id "
                      "WHERE o.seller_id=? AND o.status='delivered' GROUP BY u.id ORDER BY MAX(o.id) DESC LIMIT 30", sid)
        await show(c, card("👥 Your customers", "Tap to see orders and wallet." if rows else "No buyers yet."),
                   kb(*[[btn(f"{r['username'] or r['name']} · {r['n']} order(s)", f"{p}u:{r['id']}", BLUE)]
                        for r in rows], back))
    elif action == "u":
        buyer = int(arg)
        if uid != db.owner_id and not db.is_customer(buyer, sid):
            raise Err("Not your customer.")
        history = db.all("SELECT * FROM orders WHERE user_id=? AND seller_id=? ORDER BY id DESC LIMIT 8", buyer, sid)
        await show(c, card("👤 Customer", flow.who(db, buyer), f"Wallet with you: <b>{rs(db.balance(buyer, sid))}</b>",
                           "", *[f"#{o['id']} · {o['qty']} · {rs(o['total'])} · {o['status']}" for o in history]),
                   kb([btn("💰 Add / remove credit", f"{p}ask:credit:{buyer}", GREEN)], back))
    await answer_quietly(c)


async def answer_quietly(c):
    try:
        await c.answer()
    except TelegramAPIError:
        pass


async def clear_buttons(c):
    try:
        await c.message.edit_reply_markup(reply_markup=None)
    except (TelegramAPIError, AttributeError):
        pass


async def decide(c: CallbackQuery, db: Store, sid, oid, approve):
    uid = c.from_user.id
    o = db.order(oid, sid=sid)
    if not approve and o["method"] == "auto" and o["status"] == "awaiting":
        result = await flow.stop_order(c.bot, db, oid, "rejected", uid)
        if result == "delivered":  # it was paid after all, and stop_order has already delivered it
            await clear_buttons(c)
            return await safe_send(c.bot, uid, f"Order #{oid} was actually paid, so it was delivered.",
                                   kb([btn("🎛 Panel", f"p:{sid}:home", BLUE)]))
        if result == "unknown":
            db.decide_order(uid, sid, oid, False)
        o = db.order(oid)
    else:
        o = db.decide_order(uid, sid, oid, approve)
    if o["status"] == "delivered":
        if o["method"] == "auto" and o["gw_id"] and flow.client_for(db, sid):
            try:
                await flow.client_for(db, sid).close(o["gw_kind"], o["gw_id"])
            except gateway.GatewayError:
                pass
        await flow.deliver(c.bot, db, oid)
    else:
        await safe_send(c.bot, o["user_id"], f"❌ Payment for order #{oid} wasn't confirmed. "
                        "If money left your account, contact the seller with your UTR.")
    await clear_buttons(c)
    await safe_send(c.bot, uid, f"Order #{oid}: {o['status']}.", kb([btn("🎛 Panel", f"p:{sid}:home", BLUE)]))


async def read_codes(m: Message):
    if m.document:
        if not (m.document.file_name or "").lower().endswith(".txt") or (m.document.file_size or 0) > 1_000_000:
            raise Err("Upload a .txt file under 1 MB.")
        data = await m.bot.download(m.document)
        return data.read().decode("utf-8-sig", errors="replace")
    return m.text or ""


@router.message(Panel.value, ~F.text.startswith("/"))
async def panel_input(m: Message, state: FSMContext, db: Store):
    d = await state.get_data()
    sid, kind, uid = d["sid"], d["kind"], m.from_user.id
    db.require(uid, sid)
    text = (m.text or "").strip()
    if kind == "keys":
        await drop(m)  # never leave a secret in the chat
    if kind not in ("add", "remove", "qr") and not text:
        raise Err("Please send text.")
    if kind == "add":
        r = db.add_codes(uid, sid, await read_codes(m))
        if r["added"]:
            await react(m, "🔥")
        reply = f"✅ Added: {r['added']}\nDuplicates skipped: {r['dup']}\nWrong format: {r['bad']}"
        if r["foreign"]:
            await safe_send(m.bot, db.owner_id, f"🚨 {esc(db.seller(sid)['name'])} tried to add "
                            f"{r['foreign']} code(s) that belong to the other seller.")
    elif kind == "remove":
        removed, skipped = db.remove_codes(uid, sid, await read_codes(m))
        reply = f"➖ Removed: {removed}\nSkipped: {skipped}"
    elif kind == "edit":
        parts = text.split()
        if len(parts) != 2:
            raise Err("Send exactly: OLDCODE NEWCODE")
        db.edit_code(uid, sid, *parts)
        reply = "✏️ Code updated."
    elif kind == "price":
        price = money(text)
        if price < 100:
            raise Err("Minimum price is ₹1.")
        db.update_seller(uid, sid, price=price)
        reply = f"💵 Price is now {rs(price)}."
    elif kind == "upi":
        if "@" not in text or " " in text or len(text) > 100:
            raise Err("That doesn't look like a UPI ID.")
        db.update_seller(uid, sid, upi_id=text)
        reply = "🏦 UPI ID saved."
    elif kind == "qr":
        if not m.photo:
            raise Err("Send the QR as a photo.")
        db.update_seller(uid, sid, qr_file_id=m.photo[-1].file_id)
        reply = "🖼 QR saved. Use Preview to check it."
    elif kind == "keys":
        parts = text.split()
        if len(parts) != 2 or not parts[0].startswith("rzp_"):
            raise Err("Send: KEY_ID KEY_SECRET")
        db.set_keys(uid, sid, *parts)
        reply = "🔑 Keys saved. Now tap Test keys."
    elif kind == "name":
        db.update_seller(uid, sid, name=text[:30])
        reply = "✏️ Name updated."
    elif kind == "credit":
        buyer, amount = int(d["target"]), money(text)
        db.adjust_wallet(uid, sid, buyer, amount)
        reply = f"👛 Done. Balance: {rs(db.balance(buyer, sid))}"
        await safe_send(m.bot, buyer, f"👛 {esc(db.seller(sid)['name'])} updated your wallet. "
                        f"Balance: <b>{rs(db.balance(buyer, sid))}</b>")
    else:
        raise Err("Unknown action.")
    await state.clear()
    await m.answer(reply, reply_markup=kb([btn("🎛 Panel", f"p:{sid}:home", BLUE)]))
