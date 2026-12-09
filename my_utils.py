"""Utilites for my bot"""
from handle_database import get_locale

from math import ceil
import json
import re
import sqlite3
import discord
import aiosqlite


def update_translations():
    global TRANSLATIONS
    with open('translations.json', 'r') as file:
        TRANSLATIONS = json.load(file)


update_translations()

CURRENCY_NAME = " mech coins"
NO_MENTIONS = discord.AllowedMentions().none()


def _plural_category_pl(n):
    # Polish CLDR plural rules (integer)
    n = abs(int(n))
    mod10 = n % 10
    mod100 = n % 100
    if n == 1:
        return 'one'
    if 2 <= mod10 <= 4 and not (12 <= mod100 <= 14):
        return 'few'
    if (1 <= mod10 <= 2 and not (12 <= mod100 <= 14)) or (mod10 == 0) or (5 <= mod10 <= 9) or (12 <= mod100 <= 14):
        return 'many'
    return 'other'


def _plural_category_en(n):
    n = abs(int(n))
    return 'one' if n == 1 else 'other'


def _plural_category(locale, n):
    lang = (locale or 'en').split('-')[0].lower()
    if lang == 'pl':
        return _plural_category_pl(n)
    return _plural_category_en(n)


def _find_matching_brace(message, start):
    depth = 0
    i = start
    while i < len(message):
        ch = message[i]
        if ch == "'":
            j = i + 1
            while j < len(message):
                if message[j] == "'":
                    if j + 1 < len(message) and message[j + 1] == "'":
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            i = j
            continue
        if ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _split_icu_parts(expr):
    parts = []
    current = []
    depth = 0
    i = 0
    while i < len(expr):
        ch = expr[i]
        if ch == "'":
            current.append(ch)
            j = i + 1
            while j < len(expr):
                current.append(expr[j])
                if expr[j] == "'":
                    if j + 1 < len(expr) and expr[j + 1] == "'":
                        j += 1
                        current.append(expr[j])
                        j += 1
                        continue
                    j += 1
                    break
                j += 1
            i = j
            continue
        if ch == '{':
            depth += 1
            current.append(ch)
        elif ch == '}':
            depth -= 1
            current.append(ch)
        elif ch == ',' and depth == 0:
            parts.append(''.join(current).strip())
            current = []
        else:
            current.append(ch)
        i += 1
    parts.append(''.join(current).strip())
    return parts


def _parse_plural_options(options_str):
    options = {}
    i = 0
    length = len(options_str)
    while i < length:
        while i < length and options_str[i].isspace():
            i += 1
        if i >= length:
            break
        m = re.match(r'[=\w]+', options_str[i:])
        if not m:
            i += 1
            continue
        key = m.group(0)
        i += m.end()
        while i < length and options_str[i].isspace():
            i += 1
        if i >= length or options_str[i] != '{':
            options[key] = ''
            continue
        end = _find_matching_brace(options_str, i)
        if end == -1:
            options[key] = options_str[i + 1:]
            break
        options[key] = options_str[i + 1:end]
        i = end + 1
    return options


def _eval_icu_expr(expr, locale, values):
    parts = _split_icu_parts(expr)
    name = parts[0]
    if len(parts) == 1:
        value = values.get(name, '{' + name + '}')
        return str(value)
    fmt = parts[1].lower()
    if fmt == 'number':
        value = values.get(name, 0)
        try:
            n = int(value)
        except Exception:
            try:
                n = float(value)
            except Exception:
                return str(value)
        if isinstance(n, float) and n.is_integer():
            n = int(n)
        return str(n)
    if fmt == 'plural':
        options_str = parts[2] if len(parts) > 2 else ''
        options = _parse_plural_options(options_str)
        value = values.get(name, 0)
        try:
            n = int(value)
        except Exception:
            n = 0
        exact_key = '=' + str(n)
        if exact_key in options:
            selected = options[exact_key]
        else:
            cat = _plural_category(locale, n)
            selected = options.get(cat, options.get('other', ''))
        selected = selected.replace('#', str(n))
        if '{' in selected:
            return _parse_icu_message(selected, locale, values)
        return selected
    value = values.get(name, '{' + name + '}')
    return str(value)


def _parse_icu_message(message, locale, values):
    # Minimal ICU MessageFormat: {name}, {name, number}, {name, plural, ...}
    out = []
    i = 0
    length = len(message)
    while i < length:
        ch = message[i]
        if ch == "'":
            if i + 1 < length and message[i + 1] == "'":
                out.append("'")
                i += 2
                continue
            j = i + 1
            literal = []
            closed = False
            while j < length:
                if message[j] == "'":
                    if j + 1 < length and message[j + 1] == "'":
                        literal.append("'")
                        j += 2
                        continue
                    closed = True
                    j += 1
                    break
                literal.append(message[j])
                j += 1
            if closed:
                out.append(''.join(literal))
                i = j
                continue
            out.append("'")
            i += 1
            continue
        if ch != '{':
            out.append(ch)
            i += 1
            continue
        end = _find_matching_brace(message, i)
        if end == -1:
            out.append(message[i:])
            break
        expr = message[i + 1:end].strip()
        out.append(_eval_icu_expr(expr, locale, values))
        i = end + 1
    return ''.join(out)


def format_message(message, locale='en', **values):
    # Format a translation string using a small ICU MessageFormat subset.
    if message is None:
        return ''
    if not isinstance(message, str):
        return str(message)
    if '{' in message:
        return _parse_icu_message(message, locale, values)
    return message


def format_text(texts, locale, **values):
    # Localize (dict-or-string) then ICU-format.
    if isinstance(texts, dict):
        message = texts.get(locale, texts.get('en', texts.get('pl', '')))
    else:
        message = texts
    return format_message(message, locale, **values)



def _get_locale_sync(user_id):
    """Locale lookup for the synchronous Paginator constructor."""
    try:
        with sqlite3.connect('mechbot.db', timeout=10) as conn:
            row = conn.execute(
                "SELECT locale FROM locales WHERE user_id = ?",
                (int(user_id),)
            ).fetchone()
    except Exception:
        return 'pl'
    return row[0] if row else 'pl'


def _get_text(texts, key, locale, default):
    """Read a translated string, accepting either a locale dict or a string."""
    value = texts.get(key)
    if isinstance(value, dict):
        return value.get(locale, value.get('en', value.get('pl', default)))
    return value if value is not None else default


def build_empty_placements_embed(database, locale):
    """Return a valid leaderboard embed when there are no entries at all."""
    if database not in ('xp', 'money'):
        raise Exception("WRONG DATABASE!")

    command_texts = TRANSLATIONS['get_placements_embed']
    is_xp = database == 'xp'
    title = _get_text(
        command_texts,
        'xp_title' if is_xp else 'money_title',
        locale,
        'XP Leaderboard' if is_xp else 'Money Leaderboard',
    )
    description = _get_text(
        command_texts, 'no_entries', locale, 'No entries to display.'
    )
    embed = discord.Embed(
        title=title,
        color=discord.Color.purple() if is_xp else discord.Color.green(),
        description=description,
    )
    page_text = _get_text(command_texts, 'page', locale, 'Page %s/%s')
    try:
        embed.set_footer(text=page_text % (1, 1))
    except TypeError:
        embed.set_footer(text='Page 1/1')
    return embed


class LeftButton(discord.ui.Button):
    """Left button for Paginator"""
    def __init__(self, parent, bot, database, disabled=False):
        self.parent = parent
        self.bot = bot
        self.database = database
        super().__init__(emoji='⬅', disabled=disabled)

    async def callback(self, interaction):
        await interaction.response.defer()
        if not self.parent.leaderboard:
            return

        self.parent.page = max(1, self.parent.page - 1)
        self.parent.update_buttons()
        embed = await get_placements_embed(
            self.bot,
            self.parent.ctx,
            self.database,
            self.parent.leaderboard,
            self.parent.page,
            self.parent.lines_per_page,
        )
        self.parent.embed = embed
        await interaction.edit_original_response(embed=embed, view=self.parent)


class RightButton(discord.ui.Button):
    """Right button for Paginator"""
    def __init__(self, parent, bot, database, disabled=False):
        self.parent = parent
        self.bot = bot
        self.database = database
        super().__init__(emoji='➡', disabled=disabled)

    async def callback(self, interaction):
        await interaction.response.defer()
        if not self.parent.leaderboard:
            return

        self.parent.page = min(self.parent.last_page, self.parent.page + 1)
        self.parent.update_buttons()
        embed = await get_placements_embed(
            self.bot,
            self.parent.ctx,
            self.database,
            self.parent.leaderboard,
            self.parent.page,
            self.parent.lines_per_page,
        )
        self.parent.embed = embed
        await interaction.edit_original_response(embed=embed, view=self.parent)


class Paginator(discord.ui.View):
    """Custom paginator for embeds with 2 buttons (left and right)"""
    def __init__(self, ctx, database: str, page: int, leaderboard, lines_per_page=10, embed=None):
        super().__init__(timeout=None)
        if database not in ('xp', 'money'):
            raise Exception("WRONG DATABASE!")

        self.ctx = ctx
        self.bot = ctx.bot
        self.database = database
        self.leaderboard = leaderboard or {}
        self.lines_per_page = max(1, int(lines_per_page))
        self.last_page = max(1, ceil(len(self.leaderboard) / self.lines_per_page))
        # Keep the requested page inside the available range, including an
        # empty leaderboard (which always has a single, empty page).
        self.page = max(1, min(int(page), self.last_page))
        self.embed = embed
        if not self.leaderboard and self.embed is None:
            self.embed = build_empty_placements_embed(
                self.database, _get_locale_sync(ctx.author.id)
            )

        self.left_button = LeftButton(self, self.bot, self.database, self.page <= 1)
        self.right_button = RightButton(
            self, self.bot, self.database, self.page >= self.last_page
        )
        self.add_item(self.left_button)
        self.add_item(self.right_button)

    def update_buttons(self):
        """Disable a button only when there is no page in that direction."""
        self.left_button.disabled = not self.leaderboard or self.page <= 1
        self.right_button.disabled = not self.leaderboard or self.page >= self.last_page


def get_lvl(xp: float):
    xp_list = [1]
    xp_list.extend([i-2 for i in range(3, 100) if (2**i) <= xp])
    return xp_list[-1]


async def get_placement_sign(user_id: int, database: dict):
    """Returns a placement display when provided with a user_id and a loaded ranking"""
    placement_medals = {1: ":first_place:", 2: ":second_place:", 3: ":third_place:"}

    if str(user_id) not in database.keys():
        return -1

    # sort database by money and get placement of the user_id
    # (indexing starts from 0, that's why +1)
    placement = [
        int(k) for k, v in sorted(
            database.items(),
            key=lambda item: float(item[1]),
            reverse=True
        )
    ].index(user_id) + 1
    # if in first 3, then return medal, else return placement
    placement_sign = placement_medals.get(placement, f"**#{placement}**")
    return placement_sign


async def get_placements_embed(bot, ctx, database: str, leaderboard: dict, page: int, lines_per_page=10):
    """Returns an embed with the placements"""
    if database not in ('xp', 'money'):
        raise Exception("WRONG DATABASE!")

    async with aiosqlite.connect('mechbot.db', timeout=10) as conn:
        async with conn.cursor() as cursor:
            locale = await get_locale(cursor, ctx.author.id)
    command_texts = TRANSLATIONS['get_placements_embed']

    lines_per_page = max(1, int(lines_per_page))
    last_page = max(1, ceil(len(leaderboard) / lines_per_page))
    page = max(1, min(int(page), last_page))

    if not leaderboard:
        return build_empty_placements_embed(database, locale)

    placement_medals = {1: ":first_place:", 2: ":second_place:", 3: ":third_place:"}
    first_position = (page - 1) * lines_per_page + 1
    last_position = first_position + lines_per_page - 1
    lines = []

    for user_position, (user_id, value) in enumerate(leaderboard.items(), start=1):
        if user_position < first_position:
            continue
        if user_position > last_position:
            break

        # if in first 3, then return medal, else return user_position
        placement_sign = placement_medals.get(user_position, f"**#{user_position}**")

        try:
            user = bot.get_user(int(user_id)).mention
        except Exception:
            try:
                user = await bot.fetch_user(int(user_id))
                user = user.mention
            except Exception:
                user = f"*__{user_id}__*"

        if database == 'xp':
            user_xp = float(value)
            if user_xp.is_integer():
                user_xp = int(user_xp)
            user_lvl = get_lvl(float(user_xp))
            lines.append(f"{placement_sign} {user} **{user_xp}** xp (lvl {user_lvl})")
        else:
            lines.append(
                f"{placement_sign} {user} **{value}** {CURRENCY_NAME}"
            )

    title = _get_text(
        command_texts,
        'xp_title' if database == 'xp' else 'money_title',
        locale,
        'XP Leaderboard' if database == 'xp' else 'Money Leaderboard',
    )
    embed = discord.Embed(
        title=title,
        color=discord.Color.purple() if database == 'xp' else discord.Color.green(),
        description="\n".join(lines),
    )
    page_text = _get_text(command_texts, 'page', locale, 'Page %s/%s')
    try:
        footer = page_text % (page, last_page)
    except TypeError:
        footer = f"Page {page}/{last_page}"
    embed.set_footer(text=footer)
    return embed
