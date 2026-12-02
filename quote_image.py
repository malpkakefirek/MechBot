"""Render stylized quote images without any external image service.

The approved layout uses Georgia for everything, a dark background, a clipped
avatar circle, and one of two randomized styles with a randomized accent color.
Pillow work runs in an executor so the bot's event loop is not blocked.
"""
import asyncio
import glob
import io
import os
import re
import unicodedata
from functools import lru_cache
from typing import NamedTuple, Optional

import aiohttp
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

WIDTH = 900
HEIGHT = 500

STYLES = ('left', 'right')
COLORS = {
    'gold': (200, 165, 105),
    'cyan': (92, 200, 210),
    'violet': (180, 140, 220),
    'copper': (210, 140, 95),
}
COLOR_NAMES = tuple(COLORS)
DEFAULT_STYLE = 'left'
DEFAULT_COLOR = 'gold'

_FONT_CANDIDATES = (
    '/System/Library/Fonts/Supplemental/Georgia.ttf',
    '/System/Library/Fonts/Georgia.ttf',
    '/usr/share/fonts/truetype/liberation2/LiberationSerif-Regular.ttf',
    'C:/Windows/Fonts/georgia.ttf',
)
_ITALIC_FONT_CANDIDATES = (
    '/System/Library/Fonts/Supplemental/Georgia Italic.ttf',
    '/usr/share/fonts/truetype/liberation2/LiberationSerif-Italic.ttf',
    'C:/Windows/Fonts/georgiai.ttf',
)
_UNICODE_FONT_CANDIDATES = tuple(dict.fromkeys((
    '/System/Library/Fonts/Supplemental/Arial Unicode.ttf',
    '/System/Library/Fonts/Hiragino Sans GB.ttc',
    '/System/Library/Fonts/Songti.ttc',
    '/System/Library/Fonts/Apple Symbols.ttf',
    '/System/Library/Fonts/Symbol.ttf',
    '/System/Library/Fonts/Apple Braille.ttf',
    '/System/Library/Fonts/Supplemental/PlantagenetCherokee.ttc',
    '/System/Library/Fonts/Supplemental/Kefa.ttc',
    '/System/Library/Fonts/Supplemental/Khmer MN.ttc',
    '/System/Library/Fonts/Supplemental/STIXGeneral.otf',
    '/System/Library/Fonts/Supplemental/STIXTwoMath.otf',
    '/Library/Fonts/NotoSansMath-Regular.ttf',
    '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',
    '/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc',
    '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
    'C:/Windows/Fonts/arialuni.ttf',
    'C:/Windows/Fonts/msyh.ttc',
    'C:/Windows/Fonts/malgun.ttf',
) + tuple(sorted(glob.glob('/System/Library/Fonts/Supplemental/NotoSans*')))
  + tuple(sorted(glob.glob('/System/Library/Fonts/Supplemental/NotoSerif*')))
  + tuple(sorted(glob.glob('/System/Library/Fonts/Noto*')))
  + tuple(sorted(glob.glob('/Library/Fonts/NotoSans*')))))
_ITALIC_UNICODE_CANDIDATES = (
    '/System/Library/Fonts/Supplemental/Arial Italic.ttf',
)
_EMOJI_FONT_CANDIDATES = (
    '/System/Library/Fonts/Apple Color Emoji.ttc',
    '/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf',
    'C:/Windows/Fonts/seguiemj.ttf',
)
_EMOJI_SIZES = (20, 64, 160)
_MISSING_CHAR = '\U0010ffff'
_FONT_SIZES = (33, 31, 29, 27, 25, 23, 21, 19, 17, 15)
_MARK_SIZE = 88
_NAME_SIZE = 30
_META_SIZE = 18
_TEXT_Y = 150
_TEXT_WIDTH = 380
_QUOTE_BOTTOM = 414
_LINE_GAP = 13

_FLAG_FIELDS = ('bold', 'italic', 'underline', 'strike', 'code', 'small')


class _Segment(NamedTuple):
    text: str
    bold: bool = False
    italic: bool = False
    underline: bool = False
    strike: bool = False
    code: bool = False
    small: bool = False


def _segment(text, flags=()):
    if isinstance(flags, str):
        flags = {flags}
    flags = set(flags)
    return _Segment(text, **{name: name in flags for name in _FLAG_FIELDS})


def _flags(segment):
    return {name for name in _FLAG_FIELDS if getattr(segment, name)}


def _merge_segments(segments):
    merged = []
    for segment in segments:
        if not segment.text:
            continue
        if merged and _flags(merged[-1]) == _flags(segment):
            flags = _flags(segment)
            merged[-1] = _segment(merged[-1].text + segment.text, flags)
        else:
            merged.append(segment)
    return merged


@lru_cache(maxsize=None)
def _load_font(path, size):
    return ImageFont.truetype(path, size)


def _font(size, italic=False):
    candidates = _ITALIC_FONT_CANDIDATES if italic else _FONT_CANDIDATES
    if italic:
        candidates += _ITALIC_UNICODE_CANDIDATES + _UNICODE_FONT_CANDIDATES
    for path in candidates:
        if not os.path.exists(path):
            continue
        try:
            return _load_font(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _font_size(font):
    return getattr(font, 'size', 33)


def _is_regional_indicator(char):
    return 0x1F1E6 <= ord(char) <= 0x1F1FF


def _graphemes(text):
    """Group base characters with marks, modifiers, ZWJ and flag sequences."""
    clusters = []
    for char in text:
        if not clusters:
            clusters.append(char)
            continue

        previous = clusters[-1]
        codepoint = ord(char)
        joins_previous = (
            unicodedata.combining(char) != 0
            or unicodedata.category(char) in ('Mn', 'Mc', 'Me')
            or char in ('\ufe0e', '\ufe0f', '\u200d')
            or previous.endswith('\u200d')
            or 0x1F3FB <= codepoint <= 0x1F3FF
            or 0xE0020 <= codepoint <= 0xE007F
            or (
                len(previous) == 1
                and _is_regional_indicator(previous)
                and _is_regional_indicator(char)
            )
        )
        if joins_previous:
            clusters[-1] += char
        else:
            clusters.append(char)
    return clusters


@lru_cache(maxsize=8192)
def _font_supports(path, size, cluster):
    try:
        font = _load_font(path, size)
    except OSError:
        return False

    missing = bytes(font.getmask(_MISSING_CHAR))
    for char in cluster:
        if (char.isspace() or char == '\u200d'
                or char in ('\ufe0e', '\ufe0f')
                or unicodedata.combining(char)):
            continue
        if bytes(font.getmask(char)) == missing:
            return False
    return True


def _emoji_font(size):
    for path in _EMOJI_FONT_CANDIDATES:
        if not os.path.exists(path):
            continue
        preferred = next((candidate for candidate in _EMOJI_SIZES if candidate >= size),
                         _EMOJI_SIZES[-1])
        for candidate in (preferred,) + tuple(reversed(_EMOJI_SIZES)):
            try:
                return _load_font(path, candidate), candidate
            except OSError:
                continue
    return None, None


@lru_cache(maxsize=4096)
def _emoji_supports(cluster, size):
    font, _ = _emoji_font(size)
    if font is None:
        return False

    missing = bytes(font.getmask(_MISSING_CHAR))
    significant = [
        char for char in cluster
        if not (char.isspace() or char == '\u200d'
                or char in ('\ufe0e', '\ufe0f')
                or unicodedata.combining(char))
    ]
    if not significant:
        return False
    if all(bytes(font.getmask(char)) != missing for char in significant):
        return True
    if (len(cluster) == 2
            and all(0x1F1E6 <= ord(char) <= 0x1F1FF for char in cluster)):
        return bytes(font.getmask(cluster)) != missing
    return False


@lru_cache(maxsize=4096)
def _emoji_mask(cluster, size):
    font, native_size = _emoji_font(size)
    mask = font.getmask(cluster)
    image = Image.frombytes('L', mask.size, bytes(mask))
    scale = size / native_size
    target = (max(1, int(mask.size[0] * scale)), max(1, int(mask.size[1] * scale)))
    if target != mask.size:
        image = image.resize(target, Image.Resampling.LANCZOS)
    return image


@lru_cache(maxsize=4096)
def _emoji_image(cluster, size):
    """Render a colour emoji at the requested text size when Pillow supports it."""
    font, native_size = _emoji_font(size)
    if font is None:
        return None
    try:
        canvas = Image.new('RGBA', (native_size * 4, native_size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(canvas)
        draw.text((0, 0), cluster, font=font, embedded_color=True)
        bounds = canvas.getbbox()
        if bounds is None:
            return None
        cropped = canvas.crop(bounds)
        target = (
            max(1, round(size * cropped.width / native_size)),
            max(1, round(size * cropped.height / native_size)),
        )
        return cropped.resize(target, Image.Resampling.LANCZOS)
    except Exception:
        return None


def _resolve_glyph(cluster, size, flags=()):
    if not isinstance(flags, frozenset):
        flags = frozenset(flags)
    return _resolve_glyph_cached(cluster, size, flags)


@lru_cache(maxsize=8192)
def _resolve_glyph_cached(cluster, size, flags):
    """Prefer Georgia, then a font that actually has the glyph, then emoji."""
    candidates = []
    if 'italic' in flags:
        candidates.extend(_ITALIC_FONT_CANDIDATES)
        candidates.extend(_ITALIC_UNICODE_CANDIDATES)
    else:
        candidates.extend(_FONT_CANDIDATES)
    candidates.extend(_UNICODE_FONT_CANDIDATES)

    for path in dict.fromkeys(candidates):
        if os.path.exists(path) and _font_supports(path, size, cluster):
            return 'font', _load_font(path, size)

    if _emoji_supports(cluster, size):
        return 'emoji', None
    return 'missing', None


def _fallback_font(size):
    return _font(max(9, int(size * 0.45)))


def _fallback_label(cluster):
    points = [
        ord(char) for char in cluster
        if not (unicodedata.combining(char)
                or char in ('\u200d', '\ufe0e', '\ufe0f'))
    ]
    return f'U+{(points[0] if points else ord(cluster[0])):04X}'


def _fallback_width(draw, cluster, size):
    return max(size, draw.textlength(_fallback_label(cluster), font=_fallback_font(size)) + 8)


def _glyph_width(draw, text, size, flags=()):
    width = 0
    for cluster in _graphemes(text):
        kind, font = _resolve_glyph(cluster, size, flags)
        if kind == 'emoji':
            emoji = _emoji_image(cluster, size)
            width += emoji.width if emoji is not None else size
        elif kind == 'missing':
            width += _fallback_width(draw, cluster, size)
        else:
            width += draw.textlength(cluster, font=font)
    return width


def _draw_text_run(image, draw, x, y, text, fill, size, flags=(), bold=False):
    """Draw mixed-script text one grapheme at a time with font fallback."""
    cursor = x
    kwargs = {'stroke_width': 1, 'stroke_fill': fill} if bold else {}
    for cluster in _graphemes(text):
        kind, font = _resolve_glyph(cluster, size, flags)
        if kind == 'emoji':
            emoji = _emoji_image(cluster, size)
            if emoji is None:
                mask = _emoji_mask(cluster, size)
                emoji = Image.new('RGBA', mask.size, fill)
                emoji.putalpha(mask)
            image.alpha_composite(
                emoji, (int(cursor), y + max(0, (size - emoji.height) // 2))
            )
            cursor += emoji.width
        elif kind == 'missing':
            label = _fallback_label(cluster)
            label_font = _fallback_font(size)
            box_width = _fallback_width(draw, cluster, size)
            draw.rounded_rectangle(
                (cursor, y + 2, cursor + box_width - 1, y + size - 1),
                radius=3,
                outline=(150, 155, 165, 255),
                width=1,
            )
            draw.text(
                (cursor + 4, y + 2), label, font=label_font,
                fill=(150, 155, 165, 255),
            )
            cursor += box_width
        else:
            draw.text((cursor, y), cluster, font=font, fill=fill, **kwargs)
            cursor += draw.textlength(cluster, font=font)
    return cursor - x


_INLINE_PATTERNS = (
    (re.compile(r'\*\*\*(?=\S)(.+?)(?<=\S)\*\*\*', re.S), 'bolditalic'),
    (re.compile(r'(?<!\w)___(?=\S)(.+?)(?<=\S)___(?!\w)', re.S), 'underlineitalic'),
    (re.compile(r'\*\*(?=\S)(.+?)(?<=\S)\*\*', re.S), 'bold'),
    (re.compile(r'__(?=\S)(.+?)(?<=\S)__', re.S), 'underline'),
    (re.compile(r'(?<!\*)\*(?=\S)(.+?)(?<=\S)\*(?!\*)', re.S), 'italic'),
    (re.compile(r'(?<!\w)_(?=\S)(.+?)(?<=\S)_(?!\w)', re.S), 'italic'),
    (re.compile(r'~~(?=\S)(.+?)(?<=\S)~~', re.S), 'strike'),
    (re.compile(r'`([^`\n]+)`'), 'code'),
    (re.compile(r'\|\|(?=\S)(.+?)(?<=\S)\|\|', re.S), 'spoiler'),
)
_CODE_BLOCK_RE = re.compile(r'```([^\n`]*)\n?(.*?)```', re.S)
_SMALL_PREFIX_RE = re.compile(r'^\s*-#\s+')
_HEADER_PREFIX_RE = re.compile(r'^\s*#{1,3}\s+')


def _parse_inline(text, flags=()):
    """Parse the supported Discord inline markers into styled segments."""
    if not text:
        return []

    current_flags = set(flags)
    best = None
    for pattern, kind in _INLINE_PATTERNS:
        match = pattern.search(text)
        if match is None:
            continue
        if best is None or match.start() < best[0].start():
            best = (match, kind)
        elif (match.start() == best[0].start()
              and match.end() - match.start() > best[0].end() - best[0].start()):
            best = (match, kind)

    if best is None:
        return [_segment(text, current_flags)]

    match, kind = best
    segments = _parse_inline(text[:match.start()], current_flags)

    if kind == 'spoiler':
        segments.extend(_parse_inline(match.group(1), current_flags))
    else:
        inner_flags = set(current_flags)
        if kind == 'bolditalic':
            inner_flags.update(('bold', 'italic'))
        elif kind == 'underlineitalic':
            inner_flags.update(('underline', 'italic'))
        else:
            inner_flags.add(kind)
        segments.extend(_parse_inline(match.group(1), inner_flags))

    segments.extend(_parse_inline(text[match.end():], current_flags))
    return _merge_segments(segments)


def _strip_line_prefix(line):
    """Discord small/header prefixes are presentation markers, not text."""
    small = _SMALL_PREFIX_RE.match(line)
    if small:
        return line[small.end():], {'small'}
    header = _HEADER_PREFIX_RE.match(line)
    if header:
        return line[header.end():], set()
    return line, set()


def _parse_normal_chunk(chunk):
    lines = []
    for line in chunk.split('\n'):
        stripped, prefix_flags = _strip_line_prefix(line)
        segments = _parse_inline(stripped)
        if prefix_flags:
            segments = [
                _segment(segment.text, _flags(segment) | prefix_flags)
                for segment in segments
            ]
        lines.append(_merge_segments(segments))
    return lines


def parse_quote_markdown(text):
    """Return quote text as lines of styled segments.

    Bold, underline, strikethrough and inline code are styled. Spoilers lose
    their markers, header markers are ignored, and ``-#`` lines become gray.
    Fenced code blocks keep their line breaks and are styled as code.
    """
    source = '' if text is None else str(text)
    lines = []
    position = 0

    for match in _CODE_BLOCK_RE.finditer(source):
        lines.extend(_parse_normal_chunk(source[position:match.start()]))
        content = match.group(2).rstrip('\n')
        for code_line in content.split('\n'):
            lines.append([_segment(code_line, 'code')])
        position = match.end()

    lines.extend(_parse_normal_chunk(source[position:]))
    return lines


def _tokenize_line(segments):
    tokens = []
    for segment in segments:
        flags = _flags(segment)
        parts = re.findall(r'\s+|\S+', segment.text)
        for part in parts:
            text = ' ' if part.isspace() and 'code' not in flags else part
            tokens.append((text, flags))
    return tokens


def _line_width(draw, line, font):
    size = _font_size(font)
    return sum(_glyph_width(draw, text, size, flags) for text, flags in line)


def _split_long_token(draw, text, font, max_width, flags=()):
    size = _font_size(font)
    chunks = []
    current = ''
    for cluster in _graphemes(text):
        if not current or _glyph_width(draw, current + cluster, size, flags) <= max_width:
            current += cluster
        else:
            chunks.append(current)
            current = cluster
    if current:
        chunks.append(current)
    return chunks or ['']


def _wrap_document(draw, lines, font, max_width):
    wrapped = []
    size = _font_size(font)

    def push(current):
        while current and current[-1][0].isspace() and 'code' not in current[-1][1]:
            current.pop()
        wrapped.append(list(current))
        current.clear()

    for segments in lines:
        tokens = _tokenize_line(segments)
        current = []
        for text, flags in tokens:
            if not text:
                continue
            width = _glyph_width(draw, text, size, flags)
            is_space = text.isspace()

            if is_space and 'code' not in flags:
                if not current:
                    continue
                if _line_width(draw, current, font) + width <= max_width:
                    current.append((text, flags))
                continue

            if _line_width(draw, current, font) + width <= max_width or not current:
                current.append((text, flags))
                continue

            push(current)
            if width > max_width:
                chunks = _split_long_token(draw, text, font, max_width, flags)
                for index, chunk in enumerate(chunks):
                    if index:
                        push(current)
                    current.append((chunk, flags))
            else:
                current.append((text, flags))
        push(current)

    return wrapped


def _max_lines_for_size(size):
    return max(1, int((_QUOTE_BOTTOM - _TEXT_Y) // (size + _LINE_GAP)))


def _ellipsize_line(draw, line, font, max_width):
    if not line:
        return [_segment('…')]
    text, flags = line[-1]
    size = _font_size(font)
    text = text.rstrip() + ' …'
    while text.endswith(' …') and _glyph_width(draw, text, size, flags) > max_width and len(text) > 2:
        text = text[:-3].rstrip() + ' …'
    return line[:-1] + [_segment(text, flags)]


def _fit_document(draw, lines, max_width):
    for size in _FONT_SIZES:
        font = _font(size)
        wrapped = _wrap_document(draw, lines, font, max_width)
        if len(wrapped) <= _max_lines_for_size(size):
            return font, wrapped, size

    size = _FONT_SIZES[-1]
    font = _font(size)
    wrapped = _wrap_document(draw, lines, font, max_width)
    max_lines = _max_lines_for_size(size)
    if len(wrapped) > max_lines:
        wrapped = wrapped[:max_lines]
        wrapped[-1] = _ellipsize_line(draw, wrapped[-1], font, max_width)
    return font, wrapped, size


def _draw_styled_lines(image, draw, lines, *, x, y, font, size, accent):
    for line in lines:
        if line:
            line_width = _line_width(draw, line, font)
            if any('code' in flags for _, flags in line):
                draw.rounded_rectangle(
                    (x - 7, y - 3, x + line_width + 7, y + size + 4),
                    radius=5,
                    fill=accent + (26,),
                )

            cursor = x
            for text, flags in line:
                if 'small' in flags:
                    fill = (150, 155, 165, 255)
                elif 'code' in flags:
                    fill = (205, 214, 220, 255)
                else:
                    fill = (242, 243, 248, 255)

                token_width = _draw_text_run(
                    image, draw, cursor, y, text, fill, size,
                    flags=flags, bold='bold' in flags,
                )

                if 'underline' in flags:
                    draw.line(
                        (cursor, y + size + 2, cursor + token_width, y + size + 2),
                        fill=fill,
                        width=2,
                    )
                if 'strike' in flags:
                    draw.line(
                        (cursor, y + int(size * 0.62), cursor + token_width, y + int(size * 0.62)),
                        fill=fill,
                        width=2,
                    )
                cursor += token_width
        y += size + _LINE_GAP
    return y


def _fit_text(draw, text, size, max_width):
    text = str(text)
    if _glyph_width(draw, text, size) <= max_width:
        return text
    while text and _glyph_width(draw, text + '…', size) > max_width:
        text = text[:-1]
    return text.rstrip() + '…'


def _draw_identity(image, draw, *, x, y, display_name, username, accent):
    name = _fit_text(draw, str(display_name or 'Unknown'), _NAME_SIZE, _TEXT_WIDTH)
    _draw_text_run(
        image, draw, x, y, name, (255, 255, 255, 255), _NAME_SIZE,
        bold=True,
    )
    if username:
        meta = _fit_text(draw, f'@{username}', _META_SIZE, _TEXT_WIDTH)
        _draw_text_run(
            image, draw, x, y + 40, meta, accent + (255,), _META_SIZE
        )


def _vertical_gradient(top, bottom):
    image = Image.new('RGB', (WIDTH, HEIGHT))
    pixels = image.load()
    for y in range(HEIGHT):
        ratio = y / HEIGHT
        color = tuple(int(top[i] + (bottom[i] - top[i]) * ratio) for i in range(3))
        for x in range(WIDTH):
            pixels[x, y] = color
    return image.convert('RGBA')


def _grain(image, strength=0.018):
    noise = Image.effect_noise((WIDTH, HEIGHT), 18).convert('RGB')
    return Image.blend(image.convert('RGB'), noise, strength).convert('RGBA')


def _vignette(image, strength=0.46):
    mask = Image.radial_gradient('L').resize((WIDTH, HEIGHT))
    mask = mask.point(lambda value: int(value * strength))
    overlay = Image.new('RGBA', (WIDTH, HEIGHT), (0, 0, 0, 0))
    overlay.putalpha(mask)
    return Image.alpha_composite(image, overlay)


def _dark_background(top, bottom, accent, glow_box):
    image = _vertical_gradient(top, bottom)
    image = _grain(image)
    image = _vignette(image)

    glow = Image.new('RGBA', (WIDTH, HEIGHT), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse(glow_box, fill=accent + (42,))
    return Image.alpha_composite(image, glow.filter(ImageFilter.GaussianBlur(64)))


def _paste_shadowed(canvas, layer, xy, blur=28, alpha=170):
    shadow = Image.new('RGBA', canvas.size, (0, 0, 0, 0))
    shadow.paste((0, 0, 0, alpha), xy, layer.getchannel('A'))
    shadow = shadow.filter(ImageFilter.GaussianBlur(blur))
    canvas = Image.alpha_composite(canvas, shadow)
    canvas.alpha_composite(layer, xy)
    return canvas


def _circular_avatar(avatar, size, saturation, center, border):
    """Crop and clip the avatar to the same mask as its border."""
    base = ImageOps.fit(
        avatar.convert('RGB'),
        (size, size),
        method=Image.Resampling.LANCZOS,
        centering=center,
    )
    base = ImageEnhance.Color(base).enhance(saturation)
    base = ImageEnhance.Contrast(base).enhance(1.06)

    scale = 4
    inset = 2
    mask_large = Image.new('L', (size * scale, size * scale), 0)
    ImageDraw.Draw(mask_large).ellipse(
        (inset * scale, inset * scale, size * scale - inset * scale, size * scale - inset * scale),
        fill=255,
    )
    mask = mask_large.resize((size, size), Image.Resampling.LANCZOS)

    out = Image.new('RGBA', (size, size), (0, 0, 0, 0))
    out.paste(base.convert('RGBA'), (0, 0), mask)
    ImageDraw.Draw(out).ellipse(
        (inset, inset, size - inset, size - inset), outline=border, width=4
    )
    return out


def _placeholder_avatar(size, border):
    out = Image.new('RGBA', (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(out)
    draw.ellipse((2, 2, size - 3, size - 3), fill=(18, 20, 28, 255), outline=border, width=4)
    return out


def _resolve_style(style):
    return style if style in STYLES else DEFAULT_STYLE


def _resolve_color(color):
    return color if color in COLORS else DEFAULT_COLOR


def _render_sync(avatar, display_name, username, text, style, color):
    accent = COLORS[_resolve_color(color)]
    style = _resolve_style(style)

    if style == 'left':
        image = _dark_background((26, 27, 34), (9, 9, 14), accent, (20, 30, 470, 480))
        avatar_xy = (70, 80)
        saturation = 0.55
        center = (0.5, 0.42)
        text_x = 455
    else:
        image = _dark_background((12, 26, 42), (5, 10, 20), accent, (470, 30, 920, 480))
        avatar_xy = (490, 80)
        saturation = 0.35
        center = (0.5, 0.25)
        text_x = 70

    if avatar is None:
        portrait = _placeholder_avatar(340, accent + (255,))
    else:
        portrait = _circular_avatar(avatar, 340, saturation, center, accent + (255,))
    image = _paste_shadowed(image, portrait, avatar_xy)

    draw = ImageDraw.Draw(image, 'RGBA')
    draw.text(
        (text_x, _TEXT_Y - 90),
        '“',
        font=_font(_MARK_SIZE),
        fill=accent + (190,),
    )

    parsed = parse_quote_markdown(text)
    font, wrapped, size = _fit_document(draw, parsed, _TEXT_WIDTH)
    end_y = _draw_styled_lines(
        image, draw, wrapped, x=text_x, y=_TEXT_Y, font=font, size=size, accent=accent
    )
    _draw_identity(
        image, draw,
        x=text_x,
        y=end_y + 26,
        display_name=display_name,
        username=username,
        accent=accent,
    )

    output = io.BytesIO()
    image.convert('RGB').save(output, format='PNG')
    output.seek(0)
    return output


async def _fetch_avatar(url):
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=10)) as response:
                response.raise_for_status()
                data = await response.read()
        return Image.open(io.BytesIO(data)).convert('RGBA')
    except Exception:
        return None


async def render_quote_image(
    avatar_url: Optional[str],
    display_name: str,
    username: Optional[str],
    text: str,
    style: str = DEFAULT_STYLE,
    color: str = DEFAULT_COLOR,
) -> io.BytesIO:
    """Return a PNG file-like object containing the stylized quote."""
    avatar = await _fetch_avatar(avatar_url) if avatar_url else None
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(
        None, _render_sync, avatar, display_name, username, text, style, color
    )
