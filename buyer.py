"""Everything a buyer sees."""
import math
import re

from aiogram import BaseMiddleware, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

import flow
from core import Store
from ui import BLUE, GREEN, RED, animate, btn, card, drop, esc, kb, react, rs, safe_send, show

router = Router()
_warned = set()


class Buy(StatesGroup):
    qty = State()
    claim = State()


async def missing_channels(bot, db: Store, uid):
    missing = []
    for ch in db.all("SELECT * FROM channels ORDER BY id"):
        try:
            m = await bot.get_chat_member(ch["chat"], uid)
            joined = m.status in ("member", "administrator", "creator") or (
                m.status == "restricted" and getattr(m, "is_member", False))
        except TelegramAPIError as e:
            joined = False
            if ch["chat"] not in _warned:
                _warned.add(ch["chat"])
                await safe_send(bot, db.owner_id,
                                f"⚠️ Can't check {esc(ch['chat'])}. Make the bot an admin there. {esc(str(e))}")
        if not joined:
            missing.append(ch)
    return missing


def join_screen(missing):
    rows = [[btn(f"📢 Join channel {i}", url=c["url"], color=BLUE)] for i, c in enumerate(missing, 1)]
    rows.append([btn("✅ I've joined", "b:home", GREEN)])
    return card("🔐 Unlock the store", "Join the channels below, then tap <b>I've joined</b>.", art="join"), kb(*rows)


class Gate(BaseMiddleware):
    """Private chats only, ban and maintenance checks, forced channel join."""

    async def __call__(self, handler, event, data):
        db, bot, user = data["db"], data["bot"], event.from_user
        is_cb = isinstance(event, CallbackQuery)
        chat = event.message.chat if is_cb else event.chat
        if not user or chat.type != "private":
            return None
        if is_cb and data.get("state"):
            await data["state"].clear()  # a button tap ends any half-finished text prompt
        row = db.upsert_user(user.id, user.username, user.full_name)
        if db.is_staff(user.id) or (not is_cb and event.text == "/id"):
            return await handler(event, data)
        blocked = "🚫 Your access is blocked." if row["banned"] else (
            "🛠 Store is under maintenance. Try again soon." if db.setting("maintenance") == "1" else None)
        paying = (not is_cb) and db.open_order(user.id) and not (event.text or "").startswith("/")
        if blocked and not paying:
            return await (event.answer(blocked, show_alert=True) if is_cb else event.answer(blocked))
        missing = [] if paying else await missing_channels(bot, db, user.id)
        if missing:
            if is_cb:
                await event.answer("Join all channels first 👇", show_alert=True)
            return await show(event, *join_screen(missing))
        return await handler(event, data)


def home_screen(db: Store, uid, name):
    wallet = sum(db.balance(uid, s["id"]) for s in db.sellers())
    rows = [[btn("🛒 Buy ₹116 cashback codes", "b:shop", GREEN)],
            [btn("📦 My orders", "b:orders", BLUE), btn("👛 Wallet", "b:wallet", BLUE)],
            [btn("❓ How it works", "b:help", BLUE)]]
    o = db.open_order(uid)
    if o:
        rows.insert(0, [btn(f"⏳ Open order #{o['id']}", "b:resume", RED)])
    sid = db.seller_of(uid)
    if sid:
        rows.append([btn("🎛 My seller panel", f"p:{sid}:home", RED)])
    if uid == db.owner_id:
        rows.append([btn("👑 Owner panel", "o:home", RED)])
    bought = db.val("SELECT COALESCE(SUM(qty),0) FROM orders WHERE user_id=? AND status='delivered'", uid)
    rank = "🥇 Gold" if bought >= 20 else "🥈 Silver" if bought >= 5 else "🥉 Bronze" if bought else "🌱 New"
    goal = next((g for g in (1, 5, 20) if bought < g), None)
    if goal:
        since = max([0] + [g for g in (1, 5, 20) if g <= bought])
        filled = 6 * (bought - since) // (goal - since)
        progress = f"{'🟨' * filled}{'⬜' * (6 - filled)} {goal - bought} to next rank"
    else:
        progress = "🟨🟨🟨🟨🟨🟨 top rank"
    title = esc(db.setting("title", "₹116 Cashback Code Store"))
    return card(f"💎 {title}", f"Welcome, <b>{esc(name)}</b>!", "",
                "<blockquote>⚡ Fast delivery\n🛡 Two trusted sellers\n👛 Wallet refunds for bad codes</blockquote>",
                f"👛 Wallet: <b>{rs(wallet)}</b>", f"🏅 Rank: <b>{rank}</b> · {bought} code(s) bought", progress,
                art="home"), kb(*rows)


@router.message(CommandStart())
async def start(m: Message, state: FSMContext, db: Store):
    await state.clear()
    await react(m, "❤")
    await drop(await animate(m.bot, m.chat.id, "Opening your store"))
    await show(m, *home_screen(db, m.from_user.id, m.from_user.first_name))


@router.message(Command("id"))
async def my_id(m: Message):
    await m.answer(f"🆔 Your Telegram ID: <code>{m.from_user.id}</code>")


@router.callback_query(F.data == "b:new")
async def home_below(c: CallbackQuery, db: Store):
    """Opens Home as a new message, so the message with the codes stays."""
    await c.answer()
    await safe_send(c.bot, c.from_user.id, *home_screen(db, c.from_user.id, c.from_user.first_name))


@router.callback_query(F.data == "b:home")
async def home(c: CallbackQuery, state: FSMContext, db: Store):
    await state.clear()
    await c.answer()
    await show(c, *home_screen(db, c.from_user.id, c.from_user.first_name))


@router.callback_query(F.data == "b:shop")
async def shop(c: CallbackQuery, state: FSMContext, db: Store):
    await state.clear()
    await c.answer()
    offers = sorted((s for s in db.sellers() if s["is_open"] and s["price"] > 0), key=lambda s: s["price"])
    in_stock = [s for s in offers if db.stock(s["id"])]
    cheapest = in_stock[0]["price"] if in_stock else None
    rows = []
    for s in offers:
        n = db.stock(s["id"])
        best = n and s["price"] == cheapest
        label = f"{'🔥' if best else '🏪'} {s['name']} · {rs(s['price'])} · " + (f"{n} left" if n else "sold out")
        rows.append([btn(label, f"b:s:{s['id']}", GREEN if best else BLUE if n else RED)])
    rows.append([btn("🏠 Home", "b:home", BLUE)])
    lines = ["Both are trusted. 🔥 marks the best price." if offers else "No seller is open right now."]
    if len(in_stock) > 1 and in_stock[-1]["price"] > cheapest:
        lines.append(f"💸 Save <b>{rs(in_stock[-1]['price'] - cheapest)}</b> per code with the 🔥 pick")
    await show(c, card("🛒 Choose your seller", *lines, art="shop"), kb(*rows))


@router.callback_query(F.data.startswith("b:s:"))
async def seller_page(c: CallbackQuery, db: Store):
    sid = int(c.data.split(":")[2])
    s, n = db.seller(sid), db.stock(sid)
    if not n or not s["is_open"]:
        return await c.answer("Sold out right now.", show_alert=True)
    await c.answer()
    level = max(1, math.ceil(5 * n / max(db.stock(x["id"]) for x in db.sellers())))
    await show(c, card(f"🏪 {esc(s['name'])}", f"Price: <b>{rs(s['price'])}</b> per code", f"In stock: <b>{n}</b>  {'🟩' * level}{'⬜' * (5 - level)}",
                       "", "How many do you want?", art="shop"),
               kb([btn(str(q), f"b:q:{sid}:{q}", BLUE) for q in (1, 2, 5, 10) if q <= n],
                  [btn("✍️ Other amount", f"b:custom:{sid}", GREEN)], [btn("⬅️ Back", "b:shop", RED)]))


def checkout(db: Store, uid, sid, qty):
    q, s = db.quote(uid, sid, qty), db.seller(sid)
    tag = f"b:pay:{sid}:{qty}"
    rows = []
    if q["due"] == 0:
        rows.append([btn("👛 Pay with wallet", f"{tag}:wallet:{q['price']}", GREEN)])
    else:
        if s["auto_on"] and s["rzp_key"]:
            rows.append([btn("⚡ Instant payment", f"{tag}:auto:{q['price']}", GREEN)])
        if s["manual_on"] and (s["upi_id"] or s["qr_file_id"]):
            rows.append([btn("🧾 Manual payment", f"{tag}:manual:{q['price']}", BLUE)])
    note = [] if rows else ["", "⚠️ This seller hasn't set up payments yet."]
    rows.append([btn("❌ Back", f"b:s:{sid}", RED)])
    return card("🧮 Checkout", f"Seller: <b>{esc(s['name'])}</b>", f"Codes: <b>{qty}</b> × {rs(q['price'])}",
                f"Total: <b>{rs(q['total'])}</b>", f"Wallet used: {rs(q['wallet'])}",
                f"To pay: <b>{rs(q['due'])}</b>", *note, art="checkout"), kb(*rows)


@router.callback_query(F.data.startswith("b:q:"))
async def quote(c: CallbackQuery, db: Store):
    _, _, sid, qty = c.data.split(":")
    screen = checkout(db, c.from_user.id, int(sid), int(qty))
    await c.answer()
    await show(c, *screen)


@router.callback_query(F.data.startswith("b:custom:"))
async def custom(c: CallbackQuery, state: FSMContext):
    await state.set_state(Buy.qty)
    await state.update_data(sid=int(c.data.split(":")[2]))
    await c.answer()
    await show(c, "Send how many codes you want (1 to 50).", kb([btn("❌ Cancel", "b:shop", RED)]))


@router.message(Buy.qty, F.text, ~F.text.startswith("/"))
async def custom_qty(m: Message, state: FSMContext, db: Store):
    if not m.text.isdecimal():
        return await m.answer("Send a number, like 3.")
    sid = (await state.get_data())["sid"]
    screen = checkout(db, m.from_user.id, sid, int(m.text))
    await state.clear()
    await show(m, *screen)


@router.callback_query(F.data.startswith("b:pay:"))
async def pay(c: CallbackQuery, db: Store):
    _, _, sid, qty, method, price = c.data.split(":")
    uid = c.from_user.id
    ttl = flow.AUTO_TTL if method == "auto" else 900
    o = db.create_order(uid, int(sid), int(qty), method, int(price), ttl)
    await c.answer("Order created ✅")
    await drop(c.message)
    if o["status"] == "delivered":
        return await flow.deliver(c.bot, db, o["id"])
    await drop(await animate(c.bot, uid, "Preparing your payment"))
    if o["method"] == "auto":
        await flow.start_auto(c.bot, db, o["id"])
    else:
        await flow.send_manual(c.bot, db, o)


@router.callback_query(F.data == "b:resume")
async def resume(c: CallbackQuery, db: Store):
    o = db.open_order(c.from_user.id)
    await c.answer()
    if not o:
        return await show(c, *home_screen(db, c.from_user.id, c.from_user.first_name))
    if o["status"] == "review":
        return await show(c, f"🔎 Order #{o['id']} is being checked by the seller.",
                          kb([btn("🏠 Home", "b:home", BLUE)]))
    if o["method"] == "manual":
        return await flow.send_manual(c.bot, db, o)
    await show(c, f"⚡ Order #{o['id']} · {rs(o['due'])}\nPay using the QR above.",
               kb([btn("🔄 Check payment", f"b:check:{o['id']}", GREEN)],
                  [btn("❌ Cancel order", f"b:cancel:{o['id']}", RED)]))


@router.callback_query(F.data.startswith("b:check:"))
async def check(c: CallbackQuery, db: Store):
    o = db.order(int(c.data.split(":")[2]), uid=c.from_user.id)
    if await flow.check_paid(c.bot, db, o["id"]):
        return await c.answer("✅ Paid and delivered!")
    await c.answer("No payment seen yet. It's checked automatically every few seconds.", show_alert=True)


@router.callback_query(F.data.startswith("b:cancel:"))
async def cancel(c: CallbackQuery, db: Store):
    o = db.order(int(c.data.split(":")[2]), uid=c.from_user.id)
    if o["status"] != "awaiting":
        return await c.answer(f"This order is already {o['status']}.", show_alert=True)
    result = await flow.stop_order(c.bot, db, o["id"], "cancelled", c.from_user.id)
    if result == "unknown":
        return await c.answer("Can't reach the payment gateway. Try again in a minute.", show_alert=True)
    await c.answer(f"Order {result}.")
    await drop(c.message)
    text, markup = home_screen(db, c.from_user.id, c.from_user.first_name)
    await safe_send(c.bot, c.from_user.id, text, markup)


@router.callback_query(F.data == "b:wallet")
async def wallet(c: CallbackQuery, db: Store):
    await c.answer()
    lines = [f"🏪 {esc(s['name'])}: <b>{rs(db.balance(c.from_user.id, s['id']))}</b>" for s in db.sellers()]
    await show(c, card("👛 Your wallet", *lines, "", "<i>Credit works only with the seller who gave it.</i>", art="wallet"),
               kb([btn("🏠 Home", "b:home", BLUE)]))


@router.callback_query(F.data == "b:orders")
async def orders(c: CallbackQuery, db: Store):
    await c.answer()
    rows = db.all("SELECT * FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 10", c.from_user.id)
    buttons = [[btn(f"#{o['id']} · {o['qty']} code(s) · {rs(o['total'])} · {o['status']}", f"b:order:{o['id']}",
                    GREEN if o["status"] == "delivered" else BLUE)] for o in rows]
    buttons.append([btn("🏠 Home", "b:home", BLUE)])
    await show(c, card("📦 My orders", "Tap one to see it." if rows else "No orders yet.", art="orders"), kb(*buttons))


@router.callback_query(F.data.startswith("b:order:"))
async def order(c: CallbackQuery, db: Store):
    o = db.order(int(c.data.split(":")[2]), uid=c.from_user.id)
    await c.answer()
    codes = [f"🎟 <code>{x['code']}</code>" for x in db.codes_of_order(o["id"])] if o["status"] == "delivered" else []
    rows = [[btn("⚠️ Code not working", f"b:claim:{o['id']}", RED)]] if codes else []
    rows.append([btn("⬅️ Back", "b:orders", BLUE)])
    await show(c, card(f"Order #{o['id']} · {o['status']}", f"Total: {rs(o['total'])}", *codes, art="orders"), kb(*rows))


@router.callback_query(F.data.startswith("b:claim:"))
async def claim_list(c: CallbackQuery, db: Store):
    o = db.order(int(c.data.split(":")[2]), uid=c.from_user.id)
    await c.answer()
    rows = [[btn(f"🎟 {x['code']}", f"b:cc:{x['id']}", RED)] for x in db.codes_of_order(o["id"])]
    rows.append([btn("🏠 Home", "b:home", BLUE)])
    await safe_send(c.bot, c.from_user.id, "Which code isn't working?", kb(*rows))


@router.callback_query(F.data.startswith("b:cc:"))
async def claim_pick(c: CallbackQuery, state: FSMContext):
    await state.set_state(Buy.claim)
    await state.update_data(code=int(c.data.split(":")[2]))
    await c.answer()
    await show(c, "Send a screenshot of the error (add a note as the caption), or describe it in text.",
               kb([btn("❌ Cancel", "b:home", RED)]))


@router.message(Buy.claim, F.photo | F.text, ~F.text.startswith("/"))
async def claim_submit(m: Message, state: FSMContext, db: Store):
    code_id = (await state.get_data())["code"]
    await state.clear()
    photo = m.photo[-1].file_id if m.photo else None
    cid = db.open_claim(m.from_user.id, code_id, m.text or m.caption, photo)
    cl = db.claim(cid)
    await react(m, "👌")
    await m.answer("✅ Report sent to the seller.", reply_markup=kb([btn("🏠 Home", "b:home", BLUE)]))
    await flow.alert_staff(
        m.bot, db, cl["seller_id"],
        card(f"⚠️ Bad code report #{cid}", f"Buyer: {flow.who(db, m.from_user.id)}",
             f"Code: <code>{cl['code']}</code>", f"Note: {esc(cl['note'])}"),
        kb([btn("Open report", f"p:{cl['seller_id']}:c:{cid}", GREEN)]), photo)


@router.callback_query(F.data == "b:help")
async def help_(c: CallbackQuery):
    await c.answer()
    await show(c, card("❓ How it works", "1. Pick a seller and amount", "2. Pay instantly or manually",
                       "3. Get your codes here", "4. Bad code? Report it from <b>My orders</b>", art="help"),
               kb([btn("🛒 Shop", "b:shop", GREEN), btn("🏠 Home", "b:home", BLUE)]))


fallback = Router()


@fallback.message()
async def anything_else(m: Message, db: Store):
    """Manual payment proof is read from the database, so it survives a restart."""
    o = db.open_order(m.from_user.id)
    if o and o["method"] == "manual" and o["status"] == "awaiting":
        if m.photo:
            oid = db.set_proof(m.from_user.id, m.photo[-1].file_id)
            o = db.order(oid)
            await react(m, "🎉")
            await m.answer(f"🔎 Order #{oid} sent to the seller. You'll get your codes once approved.")
            sid = o["seller_id"]
            return await flow.alert_staff(
                m.bot, db, sid,
                card(f"🧾 Check payment · order #{oid}", f"Buyer: {flow.who(db, o['user_id'])}",
                     f"Amount: <b>{rs(o['due'])}</b>", f"UTR: <code>{o['utr']}</code>",
                     "<i>Confirm it in your bank app before approving.</i>"),
                kb([btn("✅ Approve", f"p:{sid}:ok:{oid}", GREEN), btn("❌ Reject", f"p:{sid}:no:{oid}", RED)]),
                o["proof"])
        utr = (m.text or "").strip()
        if re.fullmatch(r"\d{12}", utr):
            db.set_utr(m.from_user.id, utr)
            await react(m, "👍")
            return await m.answer("✅ UTR saved. Now send the payment <b>screenshot</b> as a photo.")
        return await m.answer("Send the 12-digit UTR number, then the screenshot as a photo.")
    await show(m, *home_screen(db, m.from_user.id, m.from_user.first_name))


@fallback.callback_query()
async def stale(c: CallbackQuery):
    await c.answer("This button has expired. Send /start.", show_alert=True)
