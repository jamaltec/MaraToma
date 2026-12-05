"""Gera os ícones do Maratona (PNG) só com a biblioteca padrão.

Uso:  python tools/make_icons.py
Cria web/icons/icon-192.png, icon-512.png, apple-touch-icon.png (180) e icon.svg.

Desenho: fundo escuro, triângulo de "play" laranja e uma barra de progresso verde.
"""
from __future__ import annotations

import struct
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "web" / "icons"

BG = (20, 24, 28)
TRACK = (44, 52, 64)
ORANGE = (255, 128, 0)
GREEN = (0, 224, 84)

# Coordenadas num quadro de 0 a 1 (dentro da "zona segura" de ícones maskable).
TRIANGLE = [(0.40, 0.27), (0.40, 0.61), (0.69, 0.44)]
BAR_Y, BAR_H = 0.70, 0.055
BAR_X0, BAR_X1 = 0.27, 0.73
BAR_FILL = 0.66  # fração preenchida


def _in_triangle(px, py, tri):
    (x1, y1), (x2, y2), (x3, y3) = tri

    def sign(ax, ay, bx, by, cx, cy):
        return (ax - cx) * (by - cy) - (bx - cx) * (ay - cy)

    d1 = sign(px, py, x1, y1, x2, y2)
    d2 = sign(px, py, x2, y2, x3, y3)
    d3 = sign(px, py, x3, y3, x1, y1)
    neg = d1 < 0 or d2 < 0 or d3 < 0
    pos = d1 > 0 or d2 > 0 or d3 > 0
    return not (neg and pos)


def _in_round_rect(px, py, x0, y0, x1, y1, r):
    if px < x0 or px > x1 or py < y0 or py > y1:
        return False
    cx = min(max(px, x0 + r), x1 - r)
    cy = min(max(py, y0 + r), y1 - r)
    return (px - cx) ** 2 + (py - cy) ** 2 <= r * r


def color_at(x, y):
    r = BAR_H / 2
    fill_x1 = BAR_X0 + (BAR_X1 - BAR_X0) * BAR_FILL
    if _in_round_rect(x, y, BAR_X0, BAR_Y, fill_x1, BAR_Y + BAR_H, r):
        return GREEN
    if _in_round_rect(x, y, BAR_X0, BAR_Y, BAR_X1, BAR_Y + BAR_H, r):
        return TRACK
    if _in_triangle(x, y, TRIANGLE):
        return ORANGE
    return BG


def render(size, samples=4):
    rows = []
    n = samples * samples
    for j in range(size):
        row = bytearray([0])  # filtro PNG: nenhum
        for i in range(size):
            acc = [0, 0, 0]
            for sj in range(samples):
                for si in range(samples):
                    c = color_at((i + (si + 0.5) / samples) / size, (j + (sj + 0.5) / samples) / size)
                    acc[0] += c[0]
                    acc[1] += c[1]
                    acc[2] += c[2]
            row += bytes((acc[0] // n, acc[1] // n, acc[2] // n))
        rows.append(bytes(row))
    return b"".join(rows)


def png_bytes(size):
    raw = render(size)

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")


def svg_text():
    def p(v):
        return f"{v * 512:.1f}"

    tri = " ".join(f"{p(x)},{p(y)}" for x, y in TRIANGLE)
    bar_w = (BAR_X1 - BAR_X0) * 512
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">'
        '<rect width="512" height="512" rx="112" fill="#14181c"/>'
        f'<polygon points="{tri}" fill="#ff8000" stroke="#ff8000" stroke-width="6" stroke-linejoin="round"/>'
        f'<rect x="{p(BAR_X0)}" y="{p(BAR_Y)}" width="{bar_w:.1f}" height="{p(BAR_H)}" rx="{BAR_H * 256:.1f}" fill="#2c3440"/>'
        f'<rect x="{p(BAR_X0)}" y="{p(BAR_Y)}" width="{bar_w * BAR_FILL:.1f}" height="{p(BAR_H)}" rx="{BAR_H * 256:.1f}" fill="#00e054"/>'
        "</svg>\n"
    )


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    for name, size in (("icon-192.png", 192), ("icon-512.png", 512), ("apple-touch-icon.png", 180)):
        (OUT / name).write_bytes(png_bytes(size))
        print("ok", name)
    (OUT / "icon.svg").write_text(svg_text(), encoding="utf-8")
    print("ok icon.svg")


if __name__ == "__main__":
    main()
