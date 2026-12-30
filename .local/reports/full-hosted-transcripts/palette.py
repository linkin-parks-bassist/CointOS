"""Measure only glyph interiors in the expanded transcript, not the toolbar or margins."""
from pathlib import Path
from PIL import Image


def luminance(rgb):
    def linear(v):
        v /= 255
        return v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4
    return sum(w * linear(v) for w, v in zip((.2126, .7152, .0722), rgb))


image = Image.open(Path(__file__).with_name('expanded.png')).convert('RGB')
print('class | ink | y range | exact pixels | contrast')
for name, ink, top, bottom in [
    ('status', 'B0BCFF', 840, 880), ('user', 'FFB1B5', 890, 940),
    ('event', '9EE77A', 950, 990), ('reasoning', 'B5A8C5', 1005, 1045),
    ('tool', 'FFCC80', 1070, 1110), ('output', '92D7E7', 1300, 1400),
    ('error', 'FF8475', 1410, 1510), ('assistant', 'FFF5EF', 1520, 1570),
]:
    rgb = tuple(bytes.fromhex(ink))
    area = image.crop((58, top, 770, bottom))
    count = sum(n for n, c in area.getcolors(100000) if c == rgb)
    background = max(area.getcolors(100000))[1]
    contrast = (luminance(rgb) + .05) / (luminance(background) + .05)
    print(f'{name} | #{ink} | {top}–{bottom} | {count} | {contrast:.2f}:1')
    assert count > 100 and contrast >= 4.5
