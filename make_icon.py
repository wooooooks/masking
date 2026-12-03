# -*- coding: utf-8 -*-
"""앱 아이콘(icon.ico) 생성 - 청록색 타일 위의 문서, 일부 줄이 검은 띠로 가려진(redacted) 모습."""
import os
from PIL import Image, ImageDraw

S = 1024  # 큰 캔버스에 그린 뒤 축소 (안티앨리어싱)
HERE = os.path.dirname(os.path.abspath(__file__))
im = Image.new("RGBA", (S, S), (0, 0, 0, 0))

# 배경: 대각 그라데이션 둥근 사각형 (청록 -> 짙은 청록)
grad = Image.new("RGBA", (S, S))
gp = grad.load()
c0, c1 = (32, 201, 151), (8, 98, 118)
for y in range(S):
    for x in range(S):
        t = (x + y) / (2 * (S - 1))
        gp[x, y] = tuple(int(c0[i] + (c1[i] - c0[i]) * t) for i in range(3)) + (255,)
tile = Image.new("L", (S, S), 0)
ImageDraw.Draw(tile).rounded_rectangle((24, 24, S - 24, S - 24), radius=230, fill=255)
im.paste(grad, (0, 0), tile)

d = ImageDraw.Draw(im, "RGBA")

# 문서 (접힌 모서리)
px0, py0, px1, py1, fold = 236, 150, 788, 874, 150
d.polygon([(px0 + 14, py0 + 22), (px1 - fold + 14, py0 + 22), (px1 + 14, py0 + fold + 22),
           (px1 + 14, py1 + 22), (px0 + 14, py1 + 22)], fill=(0, 0, 0, 55))  # 그림자
d.polygon([(px0, py0), (px1 - fold, py0), (px1, py0 + fold), (px1, py1), (px0, py1)], fill=(255, 255, 255, 255))
d.polygon([(px1 - fold, py0), (px1, py0 + fold), (px1 - fold, py0 + fold)], fill=(207, 238, 230, 255))

# 제목 줄 + 본문 줄
d.rounded_rectangle((px0 + 70, py0 + 84, px0 + 330, py0 + 118), radius=17, fill=(8, 98, 118, 255))
lines = [(230, 470), (300, 430), (370, 470), (440, 380), (510, 470), (580, 340)]
for y, w in lines:
    d.rounded_rectangle((px0 + 70, py0 + y, px0 + 70 + w, py0 + y + 26), radius=13, fill=(190, 205, 214, 255))

# 검은 가림 띠 (가려진 부분) - 일부 줄 위에 얹음
def bar(y, w, h=48):
    d.rounded_rectangle((px0 + 52, py0 + y - 11, px0 + 88 + w, py0 + y - 11 + h), radius=12, fill=(20, 28, 40, 255))
bar(300, 430)
bar(440, 380)
bar(580, 340)

# 모자이크 조각 하나 (이미지 가림을 암시)
bx, by, b = px0 + 380, py0 + 600, 34
cols = [(20, 28, 40), (70, 84, 104), (120, 134, 156), (44, 58, 78)]
for r in range(3):
    for c in range(4):
        d.rectangle((bx + c * b, by + r * b, bx + (c + 1) * b - 1, by + (r + 1) * b - 1), fill=cols[(r + c * 2) % 4] + (255,))

# 우하단 배지: 눈에 사선(비공개) 표시
cx, cy, R = 800, 800, 150
d.ellipse((cx - R - 12, cy - R - 12, cx + R + 12, cy + R + 12), fill=(255, 255, 255, 255))
d.ellipse((cx - R, cy - R, cx + R, cy + R), fill=(255, 107, 87, 255))
d.ellipse((cx - 84, cy - 46, cx + 84, cy + 46), outline=(255, 255, 255, 255), width=14)  # 눈
d.ellipse((cx - 26, cy - 26, cx + 26, cy + 26), fill=(255, 255, 255, 255))               # 눈동자
d.line((cx - 80, cy + 82, cx + 80, cy - 82), fill=(255, 107, 87, 255), width=34)         # 사선 테두리
d.line((cx - 80, cy + 82, cx + 80, cy - 82), fill=(255, 255, 255, 255), width=16)

out = im.resize((256, 256), Image.LANCZOS)
out.save(os.path.join(HERE, "icon.ico"),
         sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
out.save(os.path.join(HERE, "icon_preview.png"))
print("icon.ico created")
