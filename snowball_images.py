"""Static placeholder images for the snowball minigame.

Edit AVATAR_LAYOUTS to change where/how big profile pictures are placed.
Positions are top-left (x, y). Sizes are square pixels.
For scenes with AVATAR_UNDER_STATIC=True, avatars are drawn below the static image
(so transparent/static details can cover them).
"""
import asyncio
import io
import os

import aiohttp
from PIL import Image, ImageDraw, ImageOps

ASSETS_DIR = os.path.join(os.path.dirname(__file__), 'assets', 'snowball')

# Easy-to-edit avatar placement per scene.
# key: (x, y, size) or (x, y, size, border_px) where border_px=0 disables border.
AVATAR_LAYOUTS = {
    # Coordinates from design: top-left/bottom-right corners given.
    # Attacker: (318,203)-(562,447) => 244x244.
    # Defender (others): (1489,201)-(1738,450) => 249x249.
    # Defender (lose_wall): (1224,348)-(1468,592) => 244x244.
    'attack_win_wall.png': {'attacker': (318, 203, 244, 0), 'defender': (1489, 201, 249, 0)},
    'attack_win_no_wall.png': {'attacker': (318, 203, 244, 0), 'defender': (1489, 201, 249, 0)},
    'attack_lose_no_wall.png': {'attacker': (318, 203, 244, 0), 'defender': (1489, 201, 249, 0)},
    'attack_tie.png': {'attacker': (318, 203, 244, 0), 'defender': (1489, 201, 249, 0)},
    # lose_wall: defender moves; avatars go on top.
    'attack_lose_wall.png': {'attacker': (318, 203, 244, 0), 'defender': (1224, 348, 244, 0)},
    'attack_self.png': {'player': (365, 100, 170)},
    'stats.png': {'player': (700, 90, 140)},
    # Gather outcome images (6 static images; snowballs are baked in)
    'gather_mitten_normal.png': {'player': (70, 90, 150)},
    'gather_mitten_yellow.png': {'player': (70, 90, 150)},
    'gather_mitten_ice.png': {'player': (70, 90, 150)},
    'gather_shovel_normal_normal.png': {'player': (70, 90, 150)},
    'gather_shovel_normal_yellow.png': {'player': (70, 90, 150)},
    'gather_shovel_normal_ice.png': {'player': (70, 90, 150)},
}

# Scenes where avatars should be placed below the static image.
AVATAR_UNDER_STATIC = {
    'attack_win_wall.png',
    'attack_win_no_wall.png',
    'attack_lose_no_wall.png',
    'attack_tie.png'
}


def _asset_path(name):
    return os.path.join(ASSETS_DIR, name)


async def _fetch_avatar(url):
    if not url:
        return None
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=10)) as response:
                response.raise_for_status()
                return await response.read()
    except Exception:
        return None


def _circle_avatar(image_bytes, size, border=5):
    avatar = Image.open(io.BytesIO(image_bytes)).convert('RGBA')
    avatar = ImageOps.fit(avatar, (size, size), method=Image.Resampling.LANCZOS)
    mask = Image.new('L', (size, size), 0)
    draw = ImageDraw.Draw(mask)
    draw.ellipse((0, 0, size - 1, size - 1), fill=255)
    avatar.putalpha(mask)
    if not border:
        return avatar
    border_size = border * 2
    bordered = Image.new('RGBA', (size + border_size, size + border_size), (0, 0, 0, 0))
    border_draw = ImageDraw.Draw(bordered)
    border_draw.ellipse((0, 0, size + border_size - 1, size + border_size - 1), fill=(255, 255, 255, 230))
    bordered.paste(avatar, (border, border), avatar)
    return bordered


def _avatar_box(slot):
    # slot: (x, y, size) or (x, y, size, border)
    if len(slot) == 4:
        x, y, size, border = slot
    else:
        x, y, size = slot
        border = 5
    return x, y, size, border


def _paste_avatar(base, image_bytes, slot):
    x, y, size, border = _avatar_box(slot)
    avatar = _circle_avatar(image_bytes, size, border=border)
    base.alpha_composite(avatar, (x, y))


def _render_scene_sync(scene_name, avatars):
    static_img = Image.open(_asset_path(scene_name)).convert('RGBA')
    layout = AVATAR_LAYOUTS.get(scene_name, {})

    if scene_name in AVATAR_UNDER_STATIC:
        # Avatars below static image: compose on a canvas, then overlay static image.
        canvas = Image.new('RGBA', static_img.size, (0, 0, 0, 0))
        for key, image_bytes in avatars.items():
            if image_bytes and key in layout:
                _paste_avatar(canvas, image_bytes, layout[key])
        canvas.alpha_composite(static_img, (0, 0))
        result = canvas
    else:
        result = static_img
        for key, image_bytes in avatars.items():
            if image_bytes and key in layout:
                _paste_avatar(result, image_bytes, layout[key])

    output = io.BytesIO()
    result.convert('RGB').save(output, format='PNG')
    output.seek(0)
    return output


async def render_scene(scene_name, **avatar_urls):
    avatars = {}
    for key, url in avatar_urls.items():
        avatars[key] = await _fetch_avatar(url)
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, _render_scene_sync, scene_name, avatars)


def gather_scene_name(has_shovel, kinds):
    """Return static gather image filename for the outcome."""
    if not has_shovel:
        kind = kinds[0] if kinds else 'normal'
        return f"gather_mitten_{kind}.png"
    # shovel: 2 snowballs, only 1 can be special
    special = next((k for k in kinds if k != 'normal'), 'normal')
    return f"gather_shovel_normal_{special}.png"
