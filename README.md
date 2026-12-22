# Cashback code store bot

## Who opens which panel
| Who | Command | Sees |
|---|---|---|
| Owner | `/owner` | Everything, including both seller panels |
| Seller | `/panel` | Only their own shop |

Both also get a red panel button on the `/start` screen. A seller sends `/id` to the
bot to get their number, and you enter it in /owner > Sellers.

## Look
- /owner > Theme: Aurora, Sunset, Royal or Neon animated banners.
- Payment messages show a live countdown. Button colours are limited by Telegram
  to blue, green and red.

## Animated (premium) emoji with a friend's help
Telegram's rule: the account that **created the bot in @BotFather** needs Premium.
A friend's own Premium does not unlock it for your bot.

1. Easiest: your friend uses **Gift Premium** on your profile. You keep the bot.
2. Or buy an extra username for the bot on fragment.com.
3. Avoid moving the bot to your friend's account. Its owner gets the token and can
   take over the bot, including payments and codes.

Then add the emoji (your friend can help choose them):
- /owner > Animated emoji, then paste a pack link: `t.me/addemoji/NAME`
- or forward the bot a message of premium emoji that your friend sent you.

The bot replies whether they actually show. If Premium ends, normal emoji return.

## Run on Windows (for testing)
    py -m venv venv
    .\venv\Scripts\python.exe -m pip install -r requirements.txt
    copy .env.example .env
    notepad .env
    .\venv\Scripts\python.exe main.py

## Install on your VPS (Ubuntu, Python 3.10+). Run these on the server, not on Windows
Upload codebot.zip, then run:

    sudo apt update && sudo apt install -y python3-venv unzip
    sudo useradd -r -m -d /opt/codebot codebot
    sudo unzip codebot.zip -d /opt
    sudo chown -R codebot:codebot /opt/codebot
    cd /opt/codebot
    sudo -u codebot python3 -m venv venv
    sudo -u codebot venv/bin/pip install -r requirements.txt
    sudo -u codebot cp .env.example .env
    sudo -u codebot nano .env          # paste your @BotFather token
    sudo cp codebot.service /etc/systemd/system/
    sudo systemctl enable --now codebot
    journalctl -u codebot -f           # live log

No domain or webhook is needed. Run only one copy of the bot.

## First setup inside Telegram
1. You and both sellers press **Start** (the bot can't message anyone who hasn't).
2. You: /owner > Sellers > set each seller's numeric ID.
3. Add the bot as **admin** in your channels, then /owner > Channels > Add.
4. Each seller: /panel > Set price, Payments (QR, UPI ID), Add codes.
5. For instant payment: Payments > Set Razorpay keys > Test keys > Instant ON.
6. Restart once so the command menus update: `sudo systemctl restart codebot`

## Test before going live
Set a price of ₹1 and buy from a third account: once manual, once instant, then
report a bad code and refund it. Set the real price afterwards.

## Good to know
- Instant payment uses a Razorpay single-use QR. If your account doesn't have the
  QR feature, it uses a Razorpay payment link instead.
- After 3 gateway failures in a row, instant payment switches itself off for that
  seller and both of you get a message. Buyers are moved to manual payment.
- Manual orders wait for the seller's decision. Check the bank app before approving.
- One open order per buyer, up to 50 codes per order.
- "Sales" totals count money paid, not wallet credit spent.

## Keep private
`.env`, `secret.key` (created on first start, encrypts Razorpay secrets) and
`store.db` (all codes, orders and wallets). /owner > Export sends a database
backup; save `secret.key` separately or sellers must re-enter their keys.

## Run on Railway
1. In the service's Variables, set `BOT_TOKEN` (from @BotFather).
2. Attach a volume to the service (any mount path, for example `/data`). Without it,
   every redeploy erases codes, orders, wallets and `secret.key`.
3. Keep one replica. Telegram allows only one running copy of the bot.
