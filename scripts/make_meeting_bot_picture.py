#!/usr/bin/env python3
"""Make src/assets/meeting_bot_picture.png, the camera picture of a meeting bot.

640x360: the Speakr logo (static/img/icon-512x512.png) centred on the theme
background, with the text "Recording for Speakr" under it. Needs Pillow,
which the application itself does not; run it once after the logo changes
and commit the PNG, for example in the development image:

    docker run --rm -v "$PWD":/app -w /app --entrypoint python <image> scripts/make_meeting_bot_picture.py
"""

import os
import sys

from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOGO = os.path.join(ROOT, 'static', 'img', 'icon-512x512.png')
OUT = os.path.join(ROOT, 'src', 'assets', 'meeting_bot_picture.png')
SIZE = (640, 360)
TEXT = 'Recording for Speakr'
FONTS = ('/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf',
         '/usr/share/fonts/dejavu/DejaVuSans-Bold.ttf')


def background(logo):
    """The colour of the logo's corner when it is opaque, else the dark theme colour."""
    pixel = logo.getpixel((4, 4))
    if len(pixel) == 4 and pixel[3] < 255:
        return (17, 24, 39)
    return pixel[:3]


def font(size):
    for path in FONTS:
        if os.path.exists(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default(size=size)


def main():
    logo = Image.open(LOGO).convert('RGBA')
    bg = background(logo)
    canvas = Image.new('RGB', SIZE, bg)
    mark = logo.resize((200, 200), Image.LANCZOS)
    canvas.paste(mark, ((SIZE[0] - 200) // 2, 50), mark)
    draw = ImageDraw.Draw(canvas)
    face = font(30)
    left, top, right, bottom = draw.textbbox((0, 0), TEXT, font=face)
    luminance = 0.299 * bg[0] + 0.587 * bg[1] + 0.114 * bg[2]
    colour = (245, 245, 245) if luminance < 140 else (20, 20, 20)
    draw.text(((SIZE[0] - (right - left)) // 2 - left, 275 - top), TEXT, font=face, fill=colour)
    canvas.save(OUT, 'PNG', optimize=True)
    print(f"Wrote {os.path.relpath(OUT, ROOT)} ({os.path.getsize(OUT)} bytes)")
    return 0


if __name__ == '__main__':
    sys.exit(main())
