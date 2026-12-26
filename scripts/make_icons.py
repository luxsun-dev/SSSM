"""SSSM の新しい高解像度アイコン (icon.png / icon.ico) をスーパーサンプリング描画で生成する。"""
from pathlib import Path
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "assets"


def lerp(a, b, t):
    return int(round(a + (b - a) * t))


def gradient_mask_fill(base, box, c1, c2, c3=None, vertical=False):
    """指定矩形に対して2〜3色グラデーション画像を生成する。"""
    x0, y0, x1, y1 = box
    w, h = max(1, x1 - x0), max(1, y1 - y0)
    grad = Image.new("RGBA", (w, h))
    px = grad.load()
    for y in range(h):
        for x in range(w):
            t = y / max(1, h - 1) if vertical else (x / max(1, w - 1) + y / max(1, h - 1)) * 0.5
            if c3 is not None:
                if t < 0.52:
                    k = t / 0.52
                    col = tuple(lerp(c1[i], c2[i], k) for i in range(4))
                else:
                    k = (t - 0.52) / 0.48
                    col = tuple(lerp(c2[i], c3[i], k) for i in range(4))
            else:
                col = tuple(lerp(c1[i], c2[i], t) for i in range(4))
            px[x, y] = col
    canvas = Image.new("RGBA", base.size, (0, 0, 0, 0))
    canvas.paste(grad, (x0, y0))
    return canvas


def build_icon():
    # 1024px で描画して 512px に高品質縮小することでエッジを滑らかにする
    scale = 2
    s = 512 * scale
    im = Image.new("RGBA", (s, s), (0, 0, 0, 0))

    # 外枠グラデーション（シアン → ブルー → インディゴ）
    outer_box = (40 * scale, 40 * scale, 472 * scale, 472 * scale)
    outer_mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(outer_mask).rounded_rectangle(outer_box, radius=112 * scale, fill=255)
    rim_grad = gradient_mask_fill(
        im, outer_box,
        (108, 229, 255, 255),
        (60, 156, 255, 255),
        (124, 108, 255, 255),
    )
    im = Image.composite(rim_grad, im, outer_mask)

    # 内側ダークミッドナイトベース
    inner_box = (60 * scale, 60 * scale, 452 * scale, 452 * scale)
    inner_mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(inner_mask).rounded_rectangle(inner_box, radius=96 * scale, fill=255)
    bg_grad = gradient_mask_fill(
        im, inner_box,
        (22, 39, 68, 255),
        (12, 22, 40, 255),
        (8, 14, 26, 255),
    )
    im = Image.composite(bg_grad, im, inner_mask)

    # 右上の柔らかな発光グロー
    glow = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    for step in range(18, 0, -1):
        r = int(step * 14 * scale)
        alpha = int(5 * (19 - step) / 18)
        cx, cy = 345 * scale, 150 * scale
        gd.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(92, 216, 255, alpha))
    glow_clipped = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    glow_clipped.paste(glow, (0, 0), inner_mask)
    im = Image.alpha_composite(im, glow_clipped)

    # ファインダー四隅ブラケット
    bracket_mask = Image.new("L", (s, s), 0)
    bd = ImageDraw.Draw(bracket_mask)
    bw = 26 * scale
    br = 104 * scale
    bl = 184 * scale
    corners = [
        [(br, bl), (br, br), (bl, br)],
        [(s - bl, br), (s - br, br), (s - br, bl)],
        [(s - br, s - bl), (s - br, s - br), (s - bl, s - br)],
        [(bl, s - br), (br, s - br), (br, s - bl)],
    ]
    for pts in corners:
        bd.line(pts, fill=255, width=bw, joint="curve")
        for px, py in (pts[0], pts[2]):
            r = bw // 2
            bd.ellipse((px - r, py - r, px + r, py + r), fill=255)
    bracket_grad = gradient_mask_fill(
        im, (br - bw, br - bw, s - br + bw, s - br + bw),
        (123, 240, 255, 255),
        (62, 166, 255, 255),
        (139, 116, 255, 255),
    )
    im = Image.composite(bracket_grad, im, bracket_mask)

    # 中央スクリーンショットフレーム
    frame_box = (132 * scale, 148 * scale, 380 * scale, 364 * scale)
    frame_draw = ImageDraw.Draw(im)
    frame_draw.rounded_rectangle(frame_box, radius=40 * scale, fill=(14, 29, 52, 255))

    frame_border_mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(frame_border_mask).rounded_rectangle(frame_box, radius=40 * scale, outline=255, width=18 * scale)
    frame_grad = gradient_mask_fill(
        im, frame_box,
        (108, 229, 255, 255),
        (60, 156, 255, 255),
        (124, 108, 255, 255),
    )
    im = Image.composite(frame_grad, im, frame_border_mask)

    # フレーム内クリップ用のマスク
    content_box = (146 * scale, 162 * scale, 366 * scale, 350 * scale)
    content_mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(content_mask).rounded_rectangle(content_box, radius=28 * scale, fill=255)

    # 山並みシルエット
    mt_mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(mt_mask).polygon([
        (140 * scale, 355 * scale),
        (140 * scale, 315 * scale),
        (216 * scale, 232 * scale),
        (272 * scale, 288 * scale),
        (312 * scale, 248 * scale),
        (372 * scale, 320 * scale),
        (372 * scale, 355 * scale),
    ], fill=255)
    mt_mask = Image.eval(mt_mask, lambda v: v)
    mt_clip = Image.new("L", (s, s), 0)
    mt_clip.paste(mt_mask, (0, 0), content_mask)
    mt_grad = gradient_mask_fill(
        im, content_box,
        (150, 242, 255, 255),
        (61, 139, 255, 255),
        vertical=True,
    )
    im = Image.composite(mt_grad, im, mt_clip)

    # 奥の重なり陰影
    shade = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    ImageDraw.Draw(shade).polygon([
        (220 * scale, 355 * scale),
        (288 * scale, 272 * scale),
        (366 * scale, 355 * scale),
    ], fill=(28, 62, 110, 145))
    shade_clip = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    shade_clip.paste(shade, (0, 0), content_mask)
    im = Image.alpha_composite(im, shade_clip)

    # 太陽ドット
    sun_layer = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    ImageDraw.Draw(sun_layer).ellipse(
        (284 * scale, 184 * scale, 336 * scale, 236 * scale),
        fill=(235, 251, 255, 255),
    )
    im = Image.alpha_composite(im, sun_layer)

    final = im.resize((512, 512), Image.Resampling.LANCZOS)
    final.save(OUT / "icon.png")
    final.save(OUT / "icon.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print("Generated:", OUT / "icon.png", OUT / "icon.ico")


if __name__ == "__main__":
    build_icon()
