"""Рисует icon.ico — яйцо на скруглённом квадрате. python installer/make_icon.py"""
import math
import os

from PIL import Image, ImageDraw, ImageFilter

S = 1024
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
d.rounded_rectangle((40, 40, S - 40, S - 40), radius=220, fill=(32, 32, 32, 255))
# яйцо: низ шире верха
pts = []
for i in range(360):
    t = math.radians(i)
    x, y = math.cos(t), math.sin(t)
    w = 0.78 + 0.12 * y  # y>0 — низ
    pts.append((S / 2 + x * 300 * w, S / 2 + 40 + y * 360))
shadow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
ImageDraw.Draw(shadow).polygon([(x + 18, y + 30) for x, y in pts], fill=(0, 0, 0, 150))
img.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(28)))
egg = Image.new("RGBA", (S, S), (0, 0, 0, 0))
ImageDraw.Draw(egg).polygon(pts, fill=(236, 196, 148, 255))
glow_a = Image.new("L", (S, S), 0)
ImageDraw.Draw(glow_a).ellipse((330, 250, 520, 520), fill=200)
glow = Image.new("RGBA", (S, S), (255, 248, 236, 0))
glow.putalpha(glow_a.filter(ImageFilter.GaussianBlur(50)))
egg.alpha_composite(glow)
mask = Image.new("L", (S, S), 0)
ImageDraw.Draw(mask).polygon(pts, fill=255)
img.paste(egg, (0, 0), mask)
out = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "icon.ico")
img.save(out, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
img.resize((256, 256), Image.LANCZOS).save(out.replace(".ico", ".png"))
print(out)
