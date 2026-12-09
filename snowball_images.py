"""Static placeholder images for the snowball minigame.

Edit AVATAR_LAYOUTS to change where/how big profile pictures are placed.
Positions are top-left (x, y). Sizes are square pixels.
"""
import asyncio
import io
import os

import aiohttp
from PIL import Image, ImageDraw, ImageOps

ASSETS_DIR = os.path.join(os.path.dirname(__file__), 'assets', 'snowball')

# Easy-to-edit avatar placement per scene.
# key: (x, y, size)
AVATAR_LAYOUTS = {
    'attack_win_wall.png': {'attacker': (110, 110, 170), 'defender': (620, 110, 170)},
    'attack_win_no_wall.png': {'attacker': (110, 110, 170), 'defender': (620, 110, 170)},
    'attack_lose_wall.png': {'attacker': (110, 110, 170), 'defender': (620, 110, 170)},
    'attack_lose_no_wall.png': {'attacker': (110, 110, 170), 'defender': (620, 110, 170)},
    'attack_tie.png': {'attacker': (110, 110, 170), 'defender': (620, 110, 170)},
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


def _circle_avatar(image_bytes, size):
    avatar = Image.open(io.BytesIO(image_bytes)).convert('RGBA')
    avatar = ImageOps.fit(avatar, (size, size), method=Image.Resampling.LANCZOS)
    mask = Image.new('L', (size, size), 0)
    draw = ImageDraw.Draw(mask)
    draw.ellipse((0, 0, size - 1, size - 1), fill=255)
    avatar.putalpha(mask)
    border = Image.new('RGBA', (size + 10, size + 10), (0, 0, 0, 0))
    border_draw = ImageDraw.Draw(border)
    border_draw.ellipse((0, 0, size + 9, size + 9), fill=(255, 255, 255, 230))
    border.paste(avatar, (5, 5), avatar)
    return border


def _render_scene_sync(scene_name, avatars):
    base = Image.open(_asset_path(scene_name)).convert('RGBA')
    layout = AVATAR_LAYOUTS.get(scene_name, {})
    for key, image_bytes in avatars.items():
        if not image_bytes or key not in layout:
            continue
        x, y, size = layout[key]
        avatar = _circle_avatar(image_bytes, size)
        base.alpha_composite(avatar, (x, y))
    output = io.BytesIO()
    base.convert('RGB').save(output, format='PNG')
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
