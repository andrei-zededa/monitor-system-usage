#!/usr/bin/env python3
"""Cut a tall screenshot into tiles. usage: tiles.py <png> <outprefix> <tileheight>"""
import sys
from PIL import Image
Image.MAX_IMAGE_PIXELS = None
im = Image.open(sys.argv[1]); th = int(sys.argv[3]); w, h = im.size
# find last non-background row
px = im.convert('L'); bbox = None
bg = px.getpixel((5, h - 5))
last = h
for y in range(h - 1, 0, -40):
    row = px.crop((0, y, w, y + 1)).getextrema()
    if row[0] != row[1]:
        last = min(h, y + 60); break
n = 0
for y in range(0, last, th):
    im.crop((0, y, w, min(y + th, last))).save(f"{sys.argv[2]}{n:02d}.png"); n += 1
print('size', im.size, 'content height', last, 'tiles', n)
