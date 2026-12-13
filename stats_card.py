import os
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from pathlib import Path

WIDTH = 840
MAX_DEBTS = 5
DEFAULT_THEME = "graphite"
ART_DIRECTORY = Path(__file__).resolve().parent / "assets" / "chapitos"
ART_WIDTH = 1448


@dataclass(frozen=True)
class CardLabels:
    title: str = "Счётчик долгов"
    total: str = "Всего"
    done: str = "Сделано"
    remaining: str = "Осталось"
    ready: str = "готово"
    debts: str = "Долги по предметам"
    of: str = "из"
    more: str = "Ещё {} в «Сводке»"


@dataclass(frozen=True)
class CardTheme:
    label: str
    background: str
    panel: str
    line: str
    text: str
    muted: str
    accent: str
    debt: str
    radius: int = 26
    track: str | None = None
    labels: CardLabels = CardLabels()


@dataclass(frozen=True)
class CardLayout:
    asset: str
    percent: tuple[int, int, int]
    counters: tuple[int, tuple[int, int, int], int, int]
    progress: tuple[int, int, int, int]
    sections: tuple[int, int, int, int]
    columns: tuple[tuple[int, int], tuple[int, int], tuple[int, int]]
    row_size: int
    style: str = "sans"


THEMES = {
    DEFAULT_THEME: CardTheme(
        "🌑 Графит", "#101318", "#191e25", "#39444f", "#f5f6f7",
        "#aebac7", "#23eee0", "#ff887e",
    ),
    "mandarin": CardTheme(
        "🍊 Мандарин", "#20130e", "#34231b", "#6a4937", "#fff1df",
        "#e0c3ac", "#ff841f", "#ffb46e",
    ),
    "mono": CardTheme(
        "◼️ Монохром", "#050505", "#050505", "#f1f1f1", "#ffffff",
        "#cecece", "#ffffff", "#ff337d", radius=0, track="#383838",
    ),
    "chapitos_imperator": CardTheme(
        "👑 Беларускі ЧАПІТОС-ІМПЕРАТАР", "#172017", "#142719", "#c89a42",
        "#ffe9ad", "#e0d1a2", "#ffc655", "#ffd680", radius=14, track="#6c2b27",
        labels=CardLabels(
            remaining="Засталося", of="з", more="Яшчэ {} ў зводцы",
        ),
    ),
    "chapitos_zine": CardTheme(
        "🗞 Редакция Чапитоса", "#f0e5ce", "#f8edd6", "#252312",
        "#16150f", "#41401d", "#405800", "#242e00", radius=0, track="#d4d980",
    ),
    "chapitos_pixel": CardTheme(
        "🕹 Чапитос 16-bit", "#18092b", "#200936", "#9d42e7",
        "#fff6ff", "#e0c6ef", "#41efff", "#ff57e4", radius=0, track="#58338a",
    ),
    "chapitos_noir": CardTheme(
        "🕵 Чапитос-детектив", "#100e0b", "#1a1814", "#857357",
        "#f9eace", "#d5c7aa", "#f9b329", "#ffba3c", radius=12, track="#403927",
    ),
    "chapitos_samurai": CardTheme(
        "🍁 Чапитос-самурай", "#f4e3c3", "#f7e9cd", "#a68c65",
        "#271b14", "#5a4939", "#253b69", "#962c19", radius=13, track="#d8c6a9",
    ),
}
WARHAMMER = {
    "emperor": ("Император", "#edbc5c"),
    "sanguinius": ("Сангвиний", "#ffa5ae"),
    "dreadnought": ("Дредноут", "#f7ab5a"),
    "marine": ("Ультрамарин", "#8cbfff"),
    "mechanicus": ("Адептус Механикус", "#ff8c76"),
    "necron": ("Некронский владыка", "#83e9ad"),
}
ANIME = {
    "makima": ("Макима", "#f6ca7a"),
    "turbo_granny": ("Турбабабка", "#ff8c75"),
    "gojo": ("Годжо Сатору", "#d2a8ff"),
    "mei_mei": ("Мэй Мэй", "#9bdaf0"),
    "toji": ("Тоджи", "#b6cadd"),
}
OTHER_CHARACTERS = {
    "snow_cat": ("Кошак в снегу", "#c8e2eb"),
    "sponge": ("Спанч Боб", "#ffe571"),
}
FULL_ART_THEMES = ANIME | OTHER_CHARACTERS
BANNER_ASSETS = {}
for folder, group in (("warhammer", WARHAMMER), ("new_themes", FULL_ART_THEMES)):
    for key, (name, accent) in group.items():
        THEMES[key] = CardTheme(name, "#151519", "#222126", "#47444a", "#fff4df",
                                "#c4bdaf", accent, accent)
        BANNER_ASSETS[key] = ART_DIRECTORY.parent / folder / f"{key}.jpg"
BANNER_ASSETS["sponge"] = BANNER_ASSETS["sponge"].with_suffix(".png")

THEME_GROUPS = {
    "warhammer": ("⚜️ Вархаммер", tuple(WARHAMMER)),
    "classic": ("🎨 Классика", (DEFAULT_THEME, "mandarin", "mono")),
    "chapitos": ("🐶 Чапитосы", (
        "chapitos_imperator", "chapitos_zine", "chapitos_pixel", "chapitos_noir", "chapitos_samurai",
    )),
    "anime": ("✨ Аниме", tuple(ANIME)),
    "characters": ("🐱 Мульт", tuple(OTHER_CHARACTERS)),
}
CHAPITOS_LAYOUTS = {
    "chapitos_imperator": CardLayout(
        "imperator.png", (222, 433, 99), (710, (335, 439, 548), 61, 88), (74, 286, 370, 582),
        (726, 826, 937, 1045), ((83, 480), (768, 322), (1363, 380)), 55, "serif",
    ),
    "chapitos_zine": CardLayout(
        "zine.png", (235, 337, 136), (492, (452, 524, 599), 64, 172), (44, 653, 508, 690),
        (726, 871, 967, 1069), ((48, 475), (763, 395), (1390, 376)), 56, "heavy",
    ),
    "chapitos_pixel": CardLayout(
        "pixel.png", (221, 443, 93), (785, (333, 446, 553), 76, 110), (57, 282, 385, 610),
        (698, 807, 919, 1024), ((76, 318), (946, 237), (1375, 274)), 48,
    ),
    "chapitos_noir": CardLayout(
        "noir.png", (199, 384, 99), (683, (248, 372, 496), 66, 83), (33, 215, 365, 547),
        (676, 800, 921, 1039), ((81, 529), (811, 320), (1368, 347)), 54, "serif",
    ),
    "chapitos_samurai": CardLayout(
        "samurai.png", (192, 407, 87), (695, (290, 402, 517), 64, 104), (39, 253, 345, 561),
        (661, 776, 912, 1048), ((213, 400), (823, 328), (1367, 326)), 55, "brush",
    ),
}


@lru_cache(maxsize=96)
def font(size, bold=False, style="sans"):
    from PIL import ImageFont

    windows = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    alternatives = {
        "serif": (windows / "georgiab.ttf", "DejaVuSerif-Bold.ttf"),
        "brush": (windows / "segoeprb.ttf", "DejaVuSerif-Bold.ttf"),
        "heavy": (windows / "seguibl.ttf",),
    }
    names = alternatives.get(style, ()) + (
        windows / ("segoeuib.ttf" if bold else "segoeui.ttf"),
        Path("/usr/share/fonts/truetype/dejavu") / ("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"),
        Path("/usr/share/fonts/dejavu-sans-fonts") / ("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"),
        Path("/system/fonts") / ("Roboto-Bold.ttf" if bold else "Roboto-Regular.ttf"),
        Path("/System/Library/Fonts/Supplemental") / ("Arial Bold.ttf" if bold else "Arial.ttf"),
        "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf",
    )
    for name in names:
        try:
            return ImageFont.truetype(str(name), size)
        except OSError:
            continue
    raise OSError("No suitable Cyrillic font found")


@lru_cache(maxsize=5)
def card_art(filename):
    from PIL import Image
    with Image.open(ART_DIRECTORY / filename) as source:
        return source.convert("RGB")


def draw_fitted(draw, x, y, value, width, size, style, color, anchor):
    typeface = font(size, True, style)
    if draw.textlength(value, font=typeface) > width:
        # Leave room for the ellipsis when a long subject name reaches the next column.
        if anchor == "lm":
            while draw.textlength(value + "…", font=typeface) > width:
                value = value[:-1]
            value = value.rstrip() + "…"
        else:
            while draw.textlength(value, font=typeface) > width:
                size -= 1
                typeface = font(size, True, style)
    draw.text((x, y), value, anchor=anchor, font=typeface, fill=color)


def render_chapitos(layout, theme, total, done, visible, extra):
    from PIL import Image, ImageDraw

    art = card_art(layout.asset)
    empty_end, first_row, second_row, footer = layout.sections
    row_bands = ((first_row, second_row), (second_row, footer))
    if visible:
        bands = [row_bands[index % 2] for index in range(len(visible))]
        height = first_row + sum(end - start for start, end in bands) + art.height - footer
        image = Image.new("RGB", (ART_WIDTH, height + (57 if extra else 0)), theme.background)
        image.paste(art.crop((0, 0, ART_WIDTH, first_row)), (0, 0))
        y = first_row
        for start, end in bands:
            image.paste(art.crop((0, start, ART_WIDTH, end)), (0, y))
            y += end - start
        image.paste(art.crop((0, footer, ART_WIDTH, art.height)), (0, y))
    else:
        bands = []
        image = art.crop((0, 0, ART_WIDTH, empty_end))

    draw = ImageDraw.Draw(image)
    ratio = done / total if total else 0
    percent = round(ratio * 100)
    track = theme.track or theme.line
    if layout.asset == "zine.png":
        left, top, right, bottom = layout.progress
        if ratio:
            draw.rounded_rectangle((left, top, left + round((right - left) * ratio), bottom), 18, fill="#c6f320")
    elif layout.asset == "pixel.png":
        degrees = ratio * 360
        for start in range(0, 360, 30):
            end = start + 24
            draw.arc(layout.progress, start - 90, end - 90, fill=track, width=35)
            if degrees > start:
                draw.arc(layout.progress, start - 90, min(end, degrees) - 90, fill=theme.accent, width=35)
    else:
        draw.ellipse(layout.progress, outline=track, width=32)
        if ratio:
            draw.arc(layout.progress, -90, ratio * 360 - 90, fill=theme.accent, width=32)

    px, py, size = layout.percent
    percent_color = theme.text if layout.asset != "samurai.png" else theme.accent
    draw.text((px, py), f"{percent}%", anchor="mm", font=font(size, True, layout.style), fill=percent_color)
    x, positions, size, width = layout.counters
    colors = (theme.text, theme.accent, theme.debt) if layout.asset != "noir.png" else (theme.text, theme.text, theme.debt)
    for y, value, color in zip(positions, (total, done, total - done), colors, strict=True):
        draw_fitted(draw, x, y, f"{value:,}".replace(",", " "), width, size, layout.style, color, "rm")

    y = first_row
    for item, (start, end) in zip(visible, bands, strict=True):
        row_height = end - start
        center = y + row_height // 2
        name = " ".join(item["name"].split())
        target, completed = item["total"], item["done"]
        values = (
            (name, theme.text, "lm"),
            (f"{completed} {theme.labels.of} {target}", theme.text, "mm"),
            (f"{theme.labels.remaining} {target - completed}", theme.debt, "rm"),
        )
        for (x, width), (value, color, anchor) in zip(layout.columns, values, strict=True):
            draw_fitted(draw, x, center, value, width, layout.row_size, layout.style, color, anchor)
        if layout.asset == "pixel.png":
            for index in range(12):
                left = 426 + 30 * index
                color = theme.accent if (index + 1) * target <= 12 * completed else track
                draw.rectangle((left, center - 13, left + 24, center + 13), fill=color)
        y += row_height
    if extra:
        draw.text((48, height + 12), theme.labels.more.format(extra), font=font(31, True), fill=theme.muted)
    return image.resize((WIDTH, round(image.height * WIDTH / ART_WIDTH)), Image.Resampling.LANCZOS)


@lru_cache(maxsize=12)
def card_banner(key):
    from PIL import Image, ImageFilter, ImageOps

    art = card_art(BANNER_ASSETS[key])
    if key not in FULL_ART_THEMES:
        return ImageOps.fit(art, (WIDTH, 420), Image.Resampling.LANCZOS)

    if key == "sponge":
        # Carry the water and sand from the original's left edge behind the statistics.
        background = art.crop((0, 0, art.width // 14, art.height))
        background = background.resize((WIDTH, 620), Image.Resampling.BICUBIC)
        background = background.filter(ImageFilter.GaussianBlur(20))
        portrait = ImageOps.contain(art, (WIDTH, 620), Image.Resampling.LANCZOS)
        edge = Image.new("L", (portrait.width, 1))
        edge.putdata([min(255, 4 * x) for x in range(portrait.width)])
        background.paste(portrait, (WIDTH - portrait.width, 0), edge.resize(portrait.size))
        art = background
    else:
        art = ImageOps.fit(art, (WIDTH, 620), Image.Resampling.LANCZOS)
    shade = Image.new("L", (WIDTH, 1))
    shade.putdata([round(205 * max(0, 1 - x / 535) ** 0.65) for x in range(WIDTH)])
    art.paste(THEMES[key].background, (0, 0, WIDTH, art.height), shade.resize(art.size))
    return art


def render_banner_card(key, theme, total, done, visible, extra):
    from PIL import Image, ImageDraw

    banner = card_banner(key)
    header_height = 420
    height = header_height
    if visible:
        height += 69 + 66 * len(visible) + (45 if extra else 0)
    image = Image.new("RGB", (WIDTH, height), theme.background)
    image.paste(banner.crop((0, 0, WIDTH, header_height)))
    if key in FULL_ART_THEMES and visible:
        continuation = banner.crop((0, header_height, WIDTH, banner.height))
        continuation = continuation.resize((WIDTH, height - header_height), Image.Resampling.BICUBIC)
        backdrop = Image.new("RGB", continuation.size, theme.background)
        image.paste(Image.blend(continuation, backdrop, 0.70), (0, header_height))
    draw = ImageDraw.Draw(image)

    # Stroke keeps the counters readable against illuminated parts of the artwork.
    def heading(x, y, value, size, color, style="sans"):
        draw.text((x, y), value, font=font(size, True, style), fill=color,
                  stroke_width=2, stroke_fill="#141319")

    label_width = draw.textlength(theme.label, font=font(32, True, "serif"))
    label_size = min(32, round(32 * 390 / label_width))
    heading(26, 23, theme.label, label_size, theme.accent, "serif")
    heading(26, 74, theme.labels.title, 40, theme.text, "serif")
    percent = round(done * 100 / total) if total else 0
    heading(26, 133, f"{percent}%", 68, theme.text)
    draw.rectangle((30, 238, 302, 245), fill=theme.line)
    if done:
        draw.rectangle((30, 238, 30 + round(272 * done / total), 245), fill=theme.accent)
    for i, (label, number) in enumerate(zip(("Всего", "Сделано", "Осталось"), (total, done, total-done))):
        y = 262 + i * 44
        heading(28, y, label, 25, theme.text)
        heading(182, y, str(number), 28, theme.accent)

    y = header_height
    if visible:
        draw.rectangle((0, y-3, WIDTH, y), fill=theme.accent)
        draw.text((28, y+10), theme.labels.debts, font=font(31, True, "serif"), fill=theme.text)
        y += 69
    for item in visible:
        draw.line((28, y, WIDTH-28, y), fill=theme.line)
        draw_fitted(draw, 28, y+31, " ".join(item["name"].split()), 345, 27, "sans", theme.text, "lm")
        draw_fitted(draw, 495, y+31, f"{item['done']} из {item['total']}", 210, 26, "sans", theme.muted, "mm")
        draw_fitted(draw, WIDTH-28, y+31, f"Осталось {item['total']-item['done']}", 194, 25, "sans", theme.accent, "rm")
        y += 66
    if extra:
        draw.text((28, y), theme.labels.more.format(extra), font=font(24), fill=theme.muted)
    return image


def render_card(items, theme_name=DEFAULT_THEME, *, image_format="PNG"):
    from PIL import Image, ImageDraw

    theme = THEMES.get(theme_name, THEMES[DEFAULT_THEME])
    labels = theme.labels
    total = sum(item["total"] for item in items)
    done = sum(item["done"] for item in items)
    debts = sorted(
        (item for item in items if item["done"] < item["total"]),
        key=lambda item: item["total"] - item["done"],
        reverse=True,
    )
    visible = debts[:MAX_DEBTS]
    extra = len(debts) - len(visible)
    output = BytesIO()
    if theme_name in BANNER_ASSETS:
        render_banner_card(theme_name, theme, total, done, visible, extra).save(output, format=image_format, quality=88)
        return output.getvalue()
    layout = CHAPITOS_LAYOUTS.get(theme_name)
    if layout:
        render_chapitos(layout, theme, total, done, visible, extra).save(output, format=image_format, quality=88)
        return output.getvalue()

    height = 388
    if visible:
        height += 90 + 76 * len(visible) + (42 if extra else 0)
    image = Image.new("RGB", (WIDTH, height), theme.background)
    draw = ImageDraw.Draw(image)
    draw.text((40, 30), labels.title, font=font(54, True), fill=theme.text)
    draw.rounded_rectangle((40, 118, 800, 348), theme.radius, fill=theme.panel, outline=theme.line, width=2)

    ring = (85, 151, 249, 315)
    draw.ellipse(ring, outline=theme.track or theme.line, width=15)
    percent = round(100 * done / total) if total else 0
    if done:
        draw.arc(ring, -90, -90 + 360 * done / total, fill=theme.accent, width=15)
    draw.text((167, 224), f"{percent}%", anchor="mm", font=font(42, True), fill=theme.text)
    draw.text((167, 265), labels.ready, anchor="mm", font=font(22), fill=theme.muted)
    draw.line((293, 153, 293, 313), fill=theme.line, width=2)

    for index, (label, value, color) in enumerate((
        (labels.total, total, theme.text),
        (labels.done, done, theme.accent),
        (labels.remaining, total - done, theme.debt if total > done else theme.muted),
    )):
        y = 176 + 56 * index
        draw.text((332, y), label, anchor="lm", font=font(30), fill=theme.muted)
        draw.text((752, y), f"{value:,}".replace(",", " "), anchor="rm", font=font(35, True), fill=color)

    if visible:
        draw.text((40, 376), labels.debts, font=font(36, True), fill=theme.text)
        row_top = 438
        panel_bottom = row_top + 76 * len(visible)
        draw.rounded_rectangle((40, row_top, 800, panel_bottom), theme.radius, fill=theme.panel, outline=theme.line, width=2)
        name_font = font(28, True)
        for index, item in enumerate(visible):
            y = row_top + 76 * index
            if index:
                draw.line((64, y, 776, y), fill=theme.line, width=2)
            name = " ".join(item["name"].split())
            if draw.textlength(name, font=name_font) > 492:
                while draw.textlength(name + "…", font=name_font) > 492:
                    name = name[:-1]
                name = name.rstrip() + "…"
            target, completed = item["total"], item["done"]
            draw.text((64, y + 29), name, anchor="lm", font=name_font, fill=theme.text)
            draw.text((64, y + 55), f"{labels.done} {completed} {labels.of} {target}", anchor="lm", font=font(22), fill=theme.muted)
            draw.text((776, y + 38), f"{labels.remaining} {target - completed}", anchor="rm", font=font(24, True), fill=theme.debt)
        if extra:
            draw.text((40, panel_bottom + 16), labels.more.format(extra), font=font(24), fill=theme.muted)

    image.save(output, format=image_format, quality=88)
    return output.getvalue()
