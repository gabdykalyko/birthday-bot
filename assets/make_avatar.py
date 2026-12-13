import math, random, sys
from PIL import Image, ImageDraw, ImageFilter

K = 4
W = 640 * K
s = lambda v: int(round(v * K))

# radial orange background
img = Image.new("RGB", (W, W))
inner, outer = (255, 168, 40), (232, 84, 20)
bg = Image.new("L", (W, W))
ImageDraw.Draw(bg).ellipse([0, 0, W, W], fill=255)
rad = Image.radial_gradient("L").resize((W, W))
img = Image.composite(Image.new("RGB", (W, W), outer), Image.new("RGB", (W, W), inner), rad)
d = ImageDraw.Draw(img, "RGBA")

# anime speed rays from the cake
cx, cy = 320, 330
for i in range(28):
    a0 = 2 * math.pi * i / 28
    a1 = a0 + 2 * math.pi / 28 * 0.45
    R = 700
    d.polygon([(s(cx), s(cy)), (s(cx + R * math.cos(a0)), s(cy + R * math.sin(a0))), (s(cx + R * math.cos(a1)), s(cy + R * math.sin(a1)))],
              fill=(255, 220, 120, 45))

def shuriken(x, y, r, rot, col=(52, 58, 72, 255)):
    pts = []
    for k in range(8):
        ang = rot + k * math.pi / 4
        rr = r if k % 2 == 0 else r * 0.32
        pts.append((s(x + rr * math.cos(ang)), s(y + rr * math.sin(ang))))
    d.polygon(pts, fill=col)
    d.ellipse([s(x - r * 0.12), s(y - r * 0.12), s(x + r * 0.12), s(y + r * 0.12)], fill=(255, 190, 80, 255))

random.seed(11)
for x, y, r in [(95, 150, 26), (545, 120, 20), (80, 430, 18), (560, 420, 24), (180, 85, 14), (470, 560, 16), (150, 560, 13)]:
    shuriken(x, y, r, random.uniform(0, math.pi))

# shadow
sh = Image.new("RGBA", (W, W), (0, 0, 0, 0))
ImageDraw.Draw(sh).ellipse([s(140), s(505), s(500), s(550)], fill=(110, 30, 0, 110))
sh = sh.filter(ImageFilter.GaussianBlur(s(10)))
img.paste(sh, (0, 0), sh)
d = ImageDraw.Draw(img, "RGBA")

def tier(x0, y0, x1, y1, body, icing):
    d.rounded_rectangle([s(x0), s(y0), s(x1), s(y1)], radius=s(20), fill=body)
    d.rounded_rectangle([s(x0), s(y0), s(x1), s(y0 + 24)], radius=s(20), fill=icing)
    n = 6
    step = (x1 - x0) / n
    for i in range(n):
        x = x0 + step * (i + 0.5)
        dh = 14 + (i % 2) * 14
        d.rounded_rectangle([s(x - 12), s(y0 + 10), s(x + 12), s(y0 + 24 + dh)], radius=s(12), fill=icing)

# plate
d.rounded_rectangle([s(135), s(505), s(505), s(527)], radius=s(11), fill=(255, 250, 240))
tier(165, 380, 475, 510, (110, 66, 46), (255, 248, 238))      # chocolate
tier(212, 290, 428, 385, (255, 140, 30), (255, 248, 238))     # orange

# forehead-protector headband around bottom tier
band_y0, band_y1 = 440, 478
d.rectangle([s(165), s(band_y0), s(475), s(band_y1)], fill=(30, 42, 74))
# tails of the knot on the right
d.polygon([(s(470), s(450)), (s(530), s(470)), (s(522), s(492)), (s(468), s(468))], fill=(30, 42, 74))
d.polygon([(s(470), s(462)), (s(512), s(505)), (s(495), s(518)), (s(462), s(474))], fill=(24, 34, 62))
# metal plate
px0, px1, py0, py1 = 255, 385, 432, 486
d.rounded_rectangle([s(px0), s(py0), s(px1), s(py1)], radius=s(8), fill=(196, 204, 214))
d.rounded_rectangle([s(px0 + 4), s(py0 + 4), s(px1 - 4), s(py0 + 14)], radius=s(5), fill=(232, 238, 244))
for bx in (px0 + 12, px1 - 12):
    for by in (py0 + 12, py1 - 12):
        d.ellipse([s(bx - 4), s(by - 4), s(bx + 4), s(by + 4)], fill=(140, 150, 162))
# engraved leaf on plate (our own simple leaf)
def leaf(cx, cy, L, Wd, ang_deg, fill, vein):
    pts = []
    for i in range(41):
        t = i / 40
        pts.append((-L / 2 + L * t, Wd / 2 * math.sin(math.pi * t)))
    pts += [(x, -y) for x, y in reversed(pts)]
    a = math.radians(ang_deg)
    poly = [(s(cx + x * math.cos(a) - y * math.sin(a)), s(cy + x * math.sin(a) + y * math.cos(a))) for x, y in pts]
    d.polygon(poly, fill=fill)
    x0, y0 = cx - L / 2 * math.cos(a), cy - L / 2 * math.sin(a)
    x1, y1 = cx + L / 2 * math.cos(a), cy + L / 2 * math.sin(a)
    d.line([s(x0), s(y0), s(x1), s(y1)], fill=vein, width=s(3))
    d.line([s(x0), s(y0), s(x0 - 9 * math.cos(a)), s(y0 - 9 * math.sin(a))], fill=vein, width=s(4))
leaf(320, 459, 54, 26, -25, (98, 108, 122), (160, 170, 182))

# candles
for x, col in [(275, (255, 255, 255)), (320, (30, 42, 74)), (365, (255, 255, 255))]:
    d.rounded_rectangle([s(x - 9), s(222), s(x + 9), s(296)], radius=s(5), fill=col)
    stripe = (255, 140, 30, 220)
    for yy in range(228, 292, 16):
        d.line([s(x - 9), s(yy + 8), s(x + 9), s(yy)], fill=stripe, width=s(4))
    glow = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse([s(x - 26), s(166), s(x + 26), s(228)], fill=(255, 245, 170, 170))
    glow = glow.filter(ImageFilter.GaussianBlur(s(8)))
    img.paste(glow, (0, 0), glow)
    d = ImageDraw.Draw(img, "RGBA")
    d.ellipse([s(x - 11), s(192), s(x + 11), s(218)], fill=(255, 120, 20))
    d.polygon([(s(x - 10), s(202)), (s(x + 10), s(202)), (s(x), s(176))], fill=(255, 120, 20))
    d.ellipse([s(x - 5), s(202), s(x + 5), s(216)], fill=(255, 240, 160))

# kunai stuck into the top tier, tilted
def kunai(tx, ty, ang_deg, length=150):
    a = math.radians(ang_deg)
    ux, uy = math.cos(a), math.sin(a)        # along the kunai, tip -> ring
    nx, ny = -uy, ux
    P = lambda t, w: (s(tx + ux * t + nx * w), s(ty + uy * t + ny * w))
    blade = 62
    d.polygon([P(0, 0), P(blade * 0.75, 14), P(blade, 7), P(blade, -7), P(blade * 0.75, -14)], fill=(170, 180, 192))
    d.polygon([P(0, 0), P(blade * 0.75, 14), P(blade, 7), P(blade, 0)], fill=(214, 222, 230))
    # wrapped handle
    d.polygon([P(blade, 6), P(length - 22, 6), P(length - 22, -6), P(blade, -6)], fill=(40, 40, 48))
    for t in range(int(blade) + 6, length - 24, 10):
        d.line([P(t, 6), P(t + 6, -6)], fill=(232, 236, 240), width=s(3))
    # ring
    rx, ry = tx + ux * (length - 8), ty + uy * (length - 8)
    d.ellipse([s(rx - 13), s(ry - 13), s(rx + 13), s(ry + 13)], outline=(170, 180, 192), width=s(6))

kunai(408, 330, -62)   # tip buried in the top tier, ring up-right

out = img.resize((640, 640), Image.LANCZOS)
out.save(sys.argv[1])
mask = Image.new("L", (640, 640), 0)
ImageDraw.Draw(mask).ellipse([0, 0, 639, 639], fill=255)
prev = Image.new("RGB", (640, 640), (24, 32, 44))
prev.paste(out, (0, 0), mask)
prev.save(sys.argv[2])
