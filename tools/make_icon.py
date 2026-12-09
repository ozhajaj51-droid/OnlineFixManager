import os
from PIL import Image, ImageDraw, ImageFont

base = os.path.dirname(os.path.abspath(__file__))
assets = os.path.join(base, "assets")
os.makedirs(assets, exist_ok=True)

def make(size):
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    r = max(3, size // 7)
    draw.rounded_rectangle([1, 1, size - 2, size - 2], radius=r, fill=(11, 15, 19, 255),
                           outline=(67, 165, 31, 255), width=max(1, size // 24))
    txt = "OF"
    fs = int(size * 0.5)
    try:
        font = ImageFont.truetype("segoeuib.ttf", fs)
    except OSError:
        font = ImageFont.load_default()
    box = draw.textbbox((0, 0), txt, font=font)
    draw.text(((size - (box[2] - box[0])) / 2 - box[0],
               (size - (box[3] - box[1])) / 2 - box[1]), txt, font=font,
              fill=(67, 165, 31, 255))
    return img

imgs = [make(s) for s in (16, 24, 32, 48, 64, 128, 256)]
out = os.path.join(assets, "icon.ico")
imgs[-1].save(out, sizes=[(i.width, i.height) for i in imgs])
print("icon:", out)
