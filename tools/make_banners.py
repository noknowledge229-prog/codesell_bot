"""Renders the animated banners in assets/. Already done for you; rerun only to change them.
Needs: pip install pillow numpy, ffmpeg, and the Poppins font."""
import math
import os
import random
import subprocess
from multiprocessing import Pool

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

W, H, N, FPS = 720, 360, 72, 24
FONT = "/usr/share/fonts/truetype/google-fonts/Poppins-{}.ttf"
OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets")
THEMES = {
    "aurora": [(91, 33, 182), (37, 99, 235), (6, 182, 172), (192, 38, 211)],
    "sunset": [(190, 18, 60), (234, 88, 12), (245, 158, 11), (219, 39, 119)],
    "royal": [(17, 24, 75), (67, 56, 202), (180, 130, 20), (88, 28, 135)],
    "neon": [(8, 8, 30), (100, 0, 160), (0, 130, 140), (170, 0, 100)],
}
SCREENS = {
    "home": ("₹116 CASHBACK", "CODE STORE"), "join": ("UNLOCK", "JOIN TO CONTINUE"),
    "shop": ("PICK A SELLER", "BEST PRICE WINS"), "checkout": ("CHECKOUT", "ONE STEP LEFT"),
    "pay": ("PAYMENT", "SECURE UPI"), "done": ("SUCCESS!", "YOUR CODES ARE HERE"),
    "wallet": ("WALLET", "YOUR CREDIT"), "orders": ("MY ORDERS", "HISTORY"),
    "help": ("HOW IT WORKS", "4 EASY STEPS"), "alert": ("REPORT", "WE WILL CHECK IT"),
    "seller": ("SELLER PANEL", "MANAGE YOUR SHOP"), "owner": ("OWNER ROOM", "FULL CONTROL"),
}


def background(colors, t):
    """Four colour blobs orbiting each other: a seamless liquid gradient."""
    w, h = W // 8, H // 8
    yy, xx = np.mgrid[0:h, 0:w].astype(float)
    total, weight = np.zeros((h, w, 3)), np.zeros((h, w, 1))
    base = [(0.1, 0.2), (0.9, 0.15), (0.8, 0.9), (0.15, 0.85)]
    for i, ((bx, by), color) in enumerate(zip(base, colors)):
        a = 2 * math.pi * t + i * 1.7
        cx, cy = (bx + 0.22 * math.cos(a)) * w, (by + 0.3 * math.sin(a)) * h
        g = (1 / (1 + ((xx - cx) ** 2 + (yy - cy) ** 2) / (w * 3.2)) ** 2)[..., None]
        total += g * np.array(color, float)
        weight += g
    return Image.fromarray((total / weight).astype(np.uint8)).resize((W, H), Image.BICUBIC).convert("RGBA")


def star(d, x, y, r, alpha):
    q = r * 0.22
    d.polygon([(x, y - r), (x + q, y - q), (x + r, y), (x + q, y + q), (x, y + r), (x - q, y + q),
               (x - r, y), (x - q, y - q)], fill=(255, 255, 255, alpha))


def fit(text, weight, size, limit):
    font = ImageFont.truetype(FONT.format(weight), size)
    while font.getlength(text) > limit:
        size -= 2
        font = ImageFont.truetype(FONT.format(weight), size)
    return font


RAINBOW = [(255, 92, 120), (255, 159, 67), (255, 222, 89), (72, 219, 140), (64, 196, 255), (130, 120, 255),
           (232, 100, 255)]
BOX = (44, 60, W - 44, H - 64)
YY, XX = np.mgrid[0:H, 0:W]
ANGLE = (np.arctan2((YY - (BOX[1] + BOX[3]) / 2) * 2.4, XX - W / 2) / (2 * math.pi)) % 1


def border_mask():
    mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(mask).rounded_rectangle(BOX, 32, outline=255, width=5)
    return mask


def particles(d, name, t, rnd):
    if name == "done":  # falling confetti
        for _ in range(70):
            x, y, p, speed = rnd.uniform(0, W), rnd.uniform(0, H), rnd.random(), rnd.choice((1, 1, 2))
            y = (y + speed * t * (H + 40)) % (H + 40) - 20
            a = 2 * math.pi * (t * 2 + p)
            dx, dy = 9 * math.cos(a), 9 * math.sin(a)
            d.polygon([(x - dx, y - dy), (x - dy / 2, y + dx / 2), (x + dx, y + dy), (x + dy / 2, y - dx / 2)],
                      fill=rnd.choice(RAINBOW) + (235,))
    elif name in ("wallet", "pay", "checkout", "home", "shop"):  # spinning coins down both sides
        font = ImageFont.truetype(FONT.format("Bold"), 20)
        for i in range(12):
            x = rnd.uniform(14, 80) if i % 2 else rnd.uniform(W - 80, W - 14)
            y, r, p = rnd.uniform(0, H), rnd.uniform(14, 22), rnd.random()
            y = (y + t * (H + 60)) % (H + 60) - 30
            half = r * abs(math.cos(2 * math.pi * (t + p))) + 2
            d.ellipse((x - half, y - r, x + half, y + r), fill=(255, 205, 60, 245), outline=(180, 120, 0, 255), width=3)
            if half > r * 0.65:
                d.text((x, y), "₹", font=font, fill=(140, 90, 0, 255), anchor="mm")
    else:  # rising bubbles
        for _ in range(18):
            x, y, r, speed = rnd.uniform(0, W), rnd.uniform(0, H), rnd.uniform(8, 36), rnd.choice((1, 1, 2))
            y = (y - speed * t * (H + 80)) % (H + 80) - 40
            d.ellipse((x - r, y - r, x + r, y + r), fill=(255, 255, 255, 26), outline=(255, 255, 255, 70))


def frame(colors, title, sub, i, name):
    t = i / N
    img = background(colors, t)
    rnd = random.Random(name)
    rays = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(rays)
    for k in range(12):  # slowly turning light rays
        a = 2 * math.pi * (k + t) / 12
        d.polygon([(W / 2, H / 2), (W / 2 + 600 * math.cos(a), H / 2 + 600 * math.sin(a)),
                   (W / 2 + 600 * math.cos(a + 0.2), H / 2 + 600 * math.sin(a + 0.2))], fill=(255, 255, 255, 22))
    img.alpha_composite(rays)
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    d.rounded_rectangle(BOX, 32, fill=(10, 8, 40, 105))
    img.alpha_composite(layer)
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    particles(d, name, t, rnd)
    for _ in range(20):  # twinkling stars
        x, y, p = rnd.uniform(20, W - 20), rnd.uniform(15, H - 15), rnd.random()
        k = max(0.0, math.sin(2 * math.pi * (t * 2 + p)))
        star(d, x, y, 3 + 10 * k, int(235 * k))
    img.alpha_composite(layer)

    hue = (ANGLE + t) % 1  # rainbow border running around the card
    rgb = np.clip(np.abs((hue[..., None] * 6 + np.array([0, 4, 2])) % 6 - 3) - 1, 0, 1)
    img.paste(Image.fromarray((rgb * 255).astype(np.uint8)).convert("RGBA"), (0, 0), border_mask())

    big, small = fit(title, "Bold", 76, W - 200), fit(sub, "Medium", 28, W - 200)
    mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(mask).text((W / 2, 154 + 5 * math.sin(2 * math.pi * t)), title, font=big, fill=255, anchor="mm")
    glow = Image.new("RGBA", (W, H), colors[3] + (0,))
    glow.putalpha(mask.filter(ImageFilter.GaussianBlur(11)).point(lambda v: min(255, v * 2)))
    img.alpha_composite(glow)
    img.paste((255, 255, 255, 255), (0, 0), mask)
    shine = Image.new("L", (W, H), 0)  # light sweeping over the title
    sx = -200 + t * (W + 400)
    ImageDraw.Draw(shine).polygon([(sx, 0), (sx + 55, 0), (sx - 35, H), (sx - 90, H)], fill=215)
    gold = np.minimum(np.array(mask), np.array(shine.filter(ImageFilter.GaussianBlur(6))))
    img.paste((255, 222, 89, 255), (0, 0), Image.fromarray(gold))

    d = ImageDraw.Draw(img)
    width = small.getlength(sub) + 50
    d.rounded_rectangle((W / 2 - width / 2, 222, W / 2 + width / 2, 270), 24, fill=(255, 255, 255, 245))
    d.text((W / 2, 246), sub, font=small, fill=(35, 20, 90), anchor="mm")
    for k in range(7):  # pulsing colour dots
        r = 5 + 3 * max(0.0, math.sin(2 * math.pi * (t * 2 - k / 7)))
        x = W / 2 + (k - 3) * 30
        d.ellipse((x - r, 330 - r, x + r, 330 + r), fill=RAINBOW[k])
    return img.convert("RGB")


def render(theme, name):
    title, sub = SCREENS[name]
    path = os.path.join(OUT, f"{theme}_{name}.mp4")
    ff = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
                           "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", "-an", "-c:v", "libx264", "-preset", "slow",
                           "-crf", "27", "-pix_fmt", "yuv420p", "-movflags", "+faststart", path],
                          stdin=subprocess.PIPE)
    for i in range(N):
        ff.stdin.write(frame(THEMES[theme], title, sub, i, name).tobytes())
    ff.stdin.close()
    if ff.wait():
        raise SystemExit("ffmpeg failed")


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    with Pool() as pool:
        pool.starmap(render, [(theme, screen) for theme in THEMES for screen in SCREENS])
    print("done")
