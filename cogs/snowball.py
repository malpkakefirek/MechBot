"""Winter holiday snowball minigame."""
import os
import random
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import aiosqlite
import discord
from discord.commands import SlashCommandGroup
from discord.ext import commands

from handle_database import (
    add_snowball_target,
    begin_immediate,
    get_locale,
    get_snowball_leaderboard,
    get_snowball_player,
    get_snowball_rank,
    get_snowball_unique_target_count,
    reset_snowball_data,
    save_snowball_player,
)
from my_utils import NO_MENTIONS, TRANSLATIONS, format_text
from snowball_images import ASSETS_DIR, gather_scene_name, render_scene

WARSAW = ZoneInfo('Europe/Warsaw')
GATHER_COOLDOWN = timedelta(minutes=5)
FREEZE_DURATION = timedelta(minutes=5)
SHIELD_DURATION = timedelta(minutes=30)
GATHER_HOUR_START = 12
GATHER_HOUR_END = 22
WALL_COST = 5
SHOVEL_COST_ICE = 2




def _texts():
    return TRANSLATIONS['snowball']


def _localized(texts, locale):
    if isinstance(texts, dict):
        return texts.get(locale, texts.get('en', texts.get('pl', '')))
    return texts


def _t(texts, locale, **values):
    if isinstance(texts, dict):
        message = texts.get(locale, texts.get('en', texts.get('pl', '')))
    else:
        message = texts
    return format_text(message, locale, **values)


def _discord_localizations(texts):
    if not isinstance(texts, dict):
        return texts
    return {'en-US': texts.get('en', ''), 'pl': texts.get('pl', '')}


async def _locale_for(user_id):
    async with aiosqlite.connect('mechbot.db', timeout=10) as conn:
        async with conn.cursor() as cursor:
            return await get_locale(cursor, user_id)


def _now():
    return datetime.now(WARSAW)


def _parse_dt(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=WARSAW)
    return dt.astimezone(WARSAW)


def _fmt_dt(dt):
    return dt.astimezone(WARSAW).isoformat()


def _active_shield_until(player, now=None):
    until = _parse_dt(player.get('shield_until'))
    if until and (now or _now()) < until:
        return until
    return None


def _snowball_power(normal, yellow, ice):
    return normal + yellow * 2 + ice * 5


def _snowball_count(normal, yellow, ice):
    return normal + yellow + ice


def _wall_defense(durability):
    if durability >= 3:
        return 5
    if durability >= 1:
        return 2
    return 0


def _wall_status_key(durability):
    if durability >= 3:
        return 'full'
    if durability >= 1:
        return 'damaged'
    return 'none'


def _auto_place_wall(player):
    if player['wall_durability'] <= 0 and player['wall_inventory'] > 0:
        player['wall_inventory'] -= 1
        player['wall_durability'] = 5
        return True
    return False


def _damage_wall(player, attack_power):
    durability = player['wall_durability']
    if durability >= 3 and attack_power > 5:
        player['wall_durability'] -= 1
        return True
    if 1 <= durability <= 2 and attack_power > 2:
        player['wall_durability'] -= 1
        return True
    return False


def _roll_gather(has_shovel):
    rolls = 2 if has_shovel else 1
    result = {'normal': 0, 'yellow': 0, 'ice': 0}
    kinds = []
    special_used = False
    for _ in range(rolls):
        can_special = not has_shovel or not special_used
        if can_special:
            roll = random.random()
            if roll < 0.02:     # 2% chance
                result['ice'] += 1
                kinds.append('ice')
                special_used = True
                continue
            if roll < 0.12:     # 10% chance
                result['yellow'] += 1
                kinds.append('yellow')
                special_used = True
                continue
        result['normal'] += 1
        kinds.append('normal')
    return result, kinds


def _name(user):
    return getattr(user, 'display_name', None) or getattr(user, 'name', str(user))


def _avatar_url(user):
    avatar = getattr(user, 'display_avatar', None)
    return avatar.url if avatar else None


class SnowballResetView(discord.ui.View):
    def __init__(self, cog, owner_id, locale):
        super().__init__(timeout=60)
        self.cog = cog
        self.owner_id = owner_id
        self.locale = locale
        texts = _texts()
        self.confirm_button.label = _localized(texts['admin_reset']['confirm_button'], locale)
        self.cancel_button.label = _localized(texts['admin_reset']['cancel_button'], locale)

    async def interaction_check(self, interaction):
        if interaction.user and interaction.user.id == self.owner_id:
            return True
        texts = _texts()
        locale = await _locale_for(interaction.user.id) if interaction.user else 'en'
        await interaction.response.send_message(
            _localized(texts['errors']['not_your_action'], locale), ephemeral=True
        )
        return False

    @discord.ui.button(style=discord.ButtonStyle.danger, custom_id=None)
    async def confirm_button(self, button, interaction):
        await self.cog._do_admin_reset(interaction, self.locale)

    @discord.ui.button(style=discord.ButtonStyle.secondary, custom_id=None)
    async def cancel_button(self, button, interaction):
        await interaction.response.edit_message(
            content=_localized(_texts()['admin_reset']['cancelled'], self.locale), view=None
        )


class SnowballActionView(discord.ui.View):
    def __init__(self, cog, owner_id, locale):
        super().__init__(timeout=300)
        self.cog = cog
        self.owner_id = owner_id
        self.locale = locale
        texts = _texts()
        self.wall_button.label = _t(texts['action']['wall_button'], locale, wall_cost=WALL_COST)
        self.eat_button.label = _localized(texts['action']['eat_button'], locale)
        self.shovel_button.label = _t(texts['action']['shovel_button'], locale, shovel_cost=SHOVEL_COST_ICE)

    async def interaction_check(self, interaction):
        if interaction.user and interaction.user.id == self.owner_id:
            return True
        texts = _texts()
        locale = await _locale_for(interaction.user.id) if interaction.user else 'en'
        await interaction.response.send_message(
            _localized(texts['errors']['not_your_action'], locale), ephemeral=True
        )
        return False

    @discord.ui.button(style=discord.ButtonStyle.secondary, custom_id=None, emoji='<:wall:1583895887808172043>')
    async def wall_button(self, button, interaction):
        locale = await _locale_for(interaction.user.id)
        await self.cog._do_buy_wall(interaction, locale)

    @discord.ui.button(style=discord.ButtonStyle.secondary, custom_id=None, emoji='<:yellow_snowball:1583895891276726393>')
    async def eat_button(self, button, interaction):
        locale = await _locale_for(interaction.user.id)
        await self.cog._do_eat_yellow(interaction, locale)

    @discord.ui.button(style=discord.ButtonStyle.secondary, custom_id=None, emoji='<:shovel:1583895886147231864>')
    async def shovel_button(self, button, interaction):
        locale = await _locale_for(interaction.user.id)
        await self.cog._do_buy_shovel(interaction, locale)


class Snowball(commands.Cog):
    """Winter holiday snowball minigame."""

    def __init__(self, bot):
        self.bot = bot
        print(f"** SUCCESSFULLY LOADED {__name__} **")

    snowball = SlashCommandGroup(
        "snowball",
        description="Winter snowball minigame",
        description_localizations=_discord_localizations(_texts()['group']['description']),
        guild_only=True,
    )

    def _embed(self, title, description, *, color=discord.Color.from_rgb(120, 190, 255)):
        embed = discord.Embed(title=title, description=description, color=color)
        return embed

    async def _send_scene(self, ctx, scene, *, embed, attacker=None, defender=None, player=None, ephemeral=False):
        kwargs = {}
        if attacker is not None and defender is not None:
            kwargs['attacker'] = _avatar_url(attacker)
            kwargs['defender'] = _avatar_url(defender)
        if player is not None:
            kwargs['player'] = _avatar_url(player)
        try:
            image = await render_scene(scene, **kwargs)
            file = discord.File(image, filename='snowball.png')
            embed.set_image(url='attachment://snowball.png')
            await ctx.respond(embed=embed, file=file, ephemeral=ephemeral)
        except Exception:
            await ctx.respond(embed=embed, ephemeral=ephemeral)

    @snowball.command(
        name="gather",
        description="Gather snowballs (every 5 minutes, during gathering hours)",
        description_localizations=_discord_localizations(_texts()['gather']['description']),
    )
    async def gather(self, ctx):
        await ctx.defer()
        locale = await _locale_for(ctx.author.id)
        texts = _texts()
        now = _now()
        if not (GATHER_HOUR_START <= now.hour < GATHER_HOUR_END):
            start = now.replace(hour=GATHER_HOUR_START, minute=0, second=0, microsecond=0)
            end = now.replace(hour=GATHER_HOUR_END, minute=0, second=0, microsecond=0)
            msg = _t(texts['errors']['too_cold'], locale,
                     start=f"<t:{int(start.timestamp())}:t>",
                     end=f"<t:{int(end.timestamp())}:t>")
            await ctx.respond(msg, ephemeral=True)
            return

        async with aiosqlite.connect('mechbot.db', timeout=10) as conn:
            async with conn.cursor() as cursor:
                await begin_immediate(conn)
                player = await get_snowball_player(cursor, ctx.guild.id, ctx.author.id)
                freeze_until = _parse_dt(player['freeze_until'])
                if freeze_until and now < freeze_until:
                    await conn.rollback()
                    ts = int(freeze_until.timestamp())
                    await ctx.respond(
                        _t(texts['errors']['frozen'], locale, timestamp=f"<t:{ts}:R>"),
                        ephemeral=True,
                    )
                    return

                last = _parse_dt(player['last_gather_at'])
                if last and now - last < GATHER_COOLDOWN:
                    await conn.rollback()
                    available_at = last + GATHER_COOLDOWN
                    ts = int(available_at.timestamp())
                    await ctx.respond(
                        _t(texts['errors']['gather_cooldown'], locale, timestamp=f"<t:{ts}:R>"),
                        ephemeral=True,
                    )
                    return

                first_gather = player['gathered_total'] == 0 and player['last_gather_at'] is None
                has_shovel = bool(player['has_shovel'])
                gained, gained_kinds = _roll_gather(has_shovel)
                player['normal_balls'] += gained['normal']
                player['yellow_balls'] += gained['yellow']
                player['ice_balls'] += gained['ice']
                player['gathered_total'] += gained['normal'] + gained['yellow'] + gained['ice']
                player['last_gather_at'] = _fmt_dt(now)
                if first_gather:
                    player['shield_until'] = _fmt_dt(now + SHIELD_DURATION)
                await save_snowball_player(cursor, player)
                await conn.commit()

        lines = []
        if gained['normal']:
            lines.append(_t(texts['gather']['got_normal'], locale, count=gained['normal']))
        if gained['yellow']:
            lines.append(_t(texts['gather']['got_yellow'], locale, count=gained['yellow']))
        if gained['ice']:
            lines.append(_t(texts['gather']['got_ice'], locale, count=gained['ice']))
        if first_gather:
            shield_ts = int((now + SHIELD_DURATION).timestamp())
            lines.append(_t(texts['gather']['shield_gained'], locale, timestamp=f"<t:{shield_ts}:t>"))
        next_ts = int((now + GATHER_COOLDOWN).timestamp())
        lines.append(_t(texts['gather']['next_gather'], locale, timestamp=f"<t:{next_ts}:R>"))
        embed = self._embed(_localized(texts['gather']['title'], locale), '\n'.join(lines))
        scene = gather_scene_name(has_shovel, gained_kinds)
        file = discord.File(os.path.join(ASSETS_DIR, scene), filename='snowball.png')
        embed.set_image(url='attachment://snowball.png')
        await ctx.respond(embed=embed, file=file)

    @snowball.command(
        name="attack",
        description="Throw all your snowballs at another player",
        description_localizations=_discord_localizations(_texts()['attack']['description']),
    )
    async def attack(
        self,
        ctx,
        user: discord.Option(
            discord.Member,
            description="Player to attack",
            description_localizations=_discord_localizations(_texts()['attack']['options']['user']),
            required=True,
        ),
    ):
        locale = await _locale_for(ctx.author.id)
        texts = _texts()
        now = _now()

        # Quick check so we can return an ephemeral error before public defer.
        # Attacking always removes the attacker's own shield, even if the attack
        # cannot be completed.
        async with aiosqlite.connect('mechbot.db', timeout=10) as conn:
            async with conn.cursor() as cursor:
                await begin_immediate(conn)
                pre_player = await get_snowball_player(cursor, ctx.guild.id, ctx.author.id)
                if _active_shield_until(pre_player, now):
                    pre_player['shield_until'] = None
                    await save_snowball_player(cursor, pre_player)
                await conn.commit()
        if _snowball_count(pre_player['normal_balls'], pre_player['yellow_balls'], pre_player['ice_balls']) <= 0:
            await ctx.respond(_localized(texts['errors']['no_snowballs_attack'], locale), ephemeral=True)
            return

        await ctx.defer()

        # Shielded targets cannot be attacked. Nothing is consumed or counted.
        async with aiosqlite.connect('mechbot.db', timeout=10) as conn:
            async with conn.cursor() as cursor:
                pre_defender = await get_snowball_player(cursor, ctx.guild.id, user.id)
        shield_until = _active_shield_until(pre_defender, now)
        if shield_until:
            embed = self._embed(
                _localized(texts['attack']['shielded_title'], locale),
                _t(texts['attack']['shielded'], locale,
                   defender=user.mention,
                   timestamp=f"<t:{int(shield_until.timestamp())}:t>"),
                color=discord.Color.from_rgb(130, 200, 255),
            )
            await ctx.respond(embed=embed)
            return

        # Self attack special case
        if user.id == ctx.author.id:
            async with aiosqlite.connect('mechbot.db', timeout=10) as conn:
                async with conn.cursor() as cursor:
                    await begin_immediate(conn)
                    player = await get_snowball_player(cursor, ctx.guild.id, ctx.author.id)
                    lost_kind = None
                    if player['normal_balls'] > 0:
                        player['normal_balls'] -= 1
                        lost_kind = 'normal'
                    elif player['yellow_balls'] > 0:
                        player['yellow_balls'] -= 1
                        lost_kind = 'yellow'
                    elif player['ice_balls'] > 0:
                        player['ice_balls'] -= 1
                        lost_kind = 'ice'
                    if not lost_kind:
                        await conn.rollback()
                        await ctx.respond(_localized(texts['errors']['no_snowballs_attack'], locale), ephemeral=True)
                        return
                    player['thrown_total'] += 1
                    player['attacks_count'] += 1
                    await add_snowball_target(cursor, ctx.guild.id, ctx.author.id, ctx.author.id)
                    await save_snowball_player(cursor, player)
                    await conn.commit()

            self_lines = texts['attack'].get('self_lines', {})
            choices = self_lines.get(locale, self_lines.get('en', ["..."]))
            line = random.choice(choices)
            line += "\n\n" + _localized(texts['attack']['self_lost'], locale)
            embed = self._embed(_localized(texts['attack']['self_title'], locale), line,
                                color=discord.Color.from_rgb(255, 210, 120))
            await self._send_scene(ctx, 'attack_self.png', embed=embed, player=ctx.author)
            return

        async with aiosqlite.connect('mechbot.db', timeout=10) as conn:
            async with conn.cursor() as cursor:
                await begin_immediate(conn)
                attacker = await get_snowball_player(cursor, ctx.guild.id, ctx.author.id)
                defender = await get_snowball_player(cursor, ctx.guild.id, user.id)

                attacker_power = _snowball_power(attacker['normal_balls'], attacker['yellow_balls'], attacker['ice_balls'])
                attacker_items = _snowball_count(attacker['normal_balls'], attacker['yellow_balls'], attacker['ice_balls'])
                if attacker_items <= 0:
                    await conn.rollback()
                    await ctx.respond(_localized(texts['errors']['no_snowballs_attack'], locale), ephemeral=True)
                    return
                defender_items_total = _snowball_count(defender['normal_balls'], defender['yellow_balls'], defender['ice_balls'])
                defender_snowball_power = _snowball_power(defender['normal_balls'], defender['yellow_balls'], defender['ice_balls'])

                wall_auto_placed = _auto_place_wall(defender)
                defender_wall_def = _wall_defense(defender['wall_durability'])
                defender_effective = defender_snowball_power + defender_wall_def

                attacker_wins = attacker_power > defender_effective
                tie = attacker_power == defender_effective

                # apply wall damage from attack (any attack attempt)
                wall_damaged = _damage_wall(defender, attacker_power)
                wall_destroyed = wall_damaged and defender['wall_durability'] == 0
                wall_deteriorated = wall_damaged and defender['wall_durability'] == 2

                # stats
                attacker['attacks_count'] += 1
                attacker['thrown_total'] += attacker_items
                await add_snowball_target(cursor, ctx.guild.id, ctx.author.id, user.id)

                defender_lost_normal = 0
                got_point = False
                freeze_applied = False
                defender_shielded = False

                if attacker_wins:
                    attacker['wins'] += 1
                    defender_had_defense = defender_items_total > 0 or defender_wall_def > 0 or wall_auto_placed
                    got_point = defender_had_defense
                    if got_point:
                        attacker['points'] += 1
                    # attacker loses all snowballs
                    attacker['normal_balls'] = 0
                    attacker['yellow_balls'] = 0
                    attacker['ice_balls'] = 0
                    # defender loses fight
                    defender['losses'] += 1
                    defender_lost_normal = min(defender['normal_balls'], attacker_power // 2)
                    defender['normal_balls'] -= defender_lost_normal
                    defender['freeze_until'] = _fmt_dt(_now() + FREEZE_DURATION)
                    freeze_applied = True
                else:
                    # defender wins (includes tie)
                    attacker['losses'] += 1
                    attacker['normal_balls'] = 0
                    attacker['yellow_balls'] = 0
                    attacker['ice_balls'] = 0
                    # no freeze for attacker on defeat per spec
                    defender['wins'] += 1
                    defender_lost_normal = min(defender['normal_balls'], attacker_power // 2)
                    defender['normal_balls'] -= defender_lost_normal

                defender_left_defenseless = (
                    _snowball_count(defender['normal_balls'], defender['yellow_balls'], defender['ice_balls']) <= 0
                    and defender['wall_durability'] <= 0
                    and defender['wall_inventory'] <= 0
                )
                if defender_left_defenseless:
                    defender['shield_until'] = _fmt_dt(now + SHIELD_DURATION)
                    defender_shielded = True

                await save_snowball_player(cursor, attacker)
                await save_snowball_player(cursor, defender)
                await conn.commit()

        # Build response
        defender_had_wall = defender_wall_def > 0 or wall_auto_placed
        if attacker_wins:
            title = _localized(texts['attack']['win_title'], locale)
            scene = 'attack_win_wall.png' if defender_had_wall else 'attack_win_no_wall.png'
            color = discord.Color.from_rgb(120, 220, 160)
            result_line = _t(texts['attack']['win'], locale, attacker=ctx.author.mention, defender=user.mention)
        elif tie:
            title = _localized(texts['attack']['tie_title'], locale)
            scene = 'attack_tie.png'
            color = discord.Color.from_rgb(180, 180, 220)
            result_line = _t(texts['attack']['tie'], locale, defender=user.mention)
        else:
            title = _localized(texts['attack']['lose_title'], locale)
            scene = 'attack_lose_wall.png' if defender_had_wall else 'attack_lose_no_wall.png'
            color = discord.Color.from_rgb(220, 120, 120)
            result_line = _t(texts['attack']['lose'], locale, defender=user.mention)

        details = []
        details.append(_t(texts['attack']['your_power'], locale, power=attacker_power))
        details.append(_t(texts['attack']['their_power'], locale, snowballs=defender_snowball_power, wall=defender_wall_def, total=defender_effective))
        if wall_auto_placed:
            details.append(_localized(texts['attack']['wall_auto_placed'], locale))
        if wall_damaged:
            if wall_destroyed:
                details.append(_localized(texts['attack']['wall_destroyed'], locale))
            elif wall_deteriorated:
                details.append(_localized(texts['attack']['wall_deteriorated'], locale))
            else:
                details.append(_localized(texts['attack']['wall_damaged'], locale))
        if got_point:
            details.append(_localized(texts['attack']['point_gained'], locale))
        elif attacker_wins:
            details.append(_localized(texts['attack']['no_point'], locale))
        else:
            if defender_lost_normal > 0:
                details.append(_t(texts['attack']['defender_lost'], locale, count=defender_lost_normal))
            else:
                details.append(_localized(texts['attack']['defender_lost_none'], locale))
        if freeze_applied:
            details.append(_t(
                texts['attack']['defender_frozen'],
                locale,
                minutes=int(FREEZE_DURATION.total_seconds() // 60),
                count=defender_lost_normal
            ))
        if defender_shielded:
            details.append(_t(
                texts['attack']['defender_shielded'],
                locale,
                minutes=int(SHIELD_DURATION.total_seconds() // 60),
            ))
        details.append(_localized(texts['attack']['snowballs_lost'], locale))

        embed = self._embed(title, result_line + "\n\n" + "\n".join(details), color=color)
        await self._send_scene(ctx, scene, embed=embed, attacker=ctx.author, defender=user)

    async def _send_action_result(self, interaction, embed, player, locale, image_name=None):
        texts = _texts()
        remaining = _t(
            texts['action']['remaining'],
            locale,
            normal=player['normal_balls'],
            yellow=player['yellow_balls'],
            ice=player['ice_balls']
        )
        file = None
        if image_name:
            file = discord.File(os.path.join(ASSETS_DIR, image_name), filename='snowball.png')
            embed.set_image(url='attachment://snowball.png')
        await interaction.response.send_message(embed=embed, file=file)
        await interaction.followup.send(remaining, ephemeral=True)

    async def _send_action_error(self, interaction, message):
        await interaction.response.send_message(message, ephemeral=True)

    async def _do_buy_wall(self, interaction, locale):
        texts = _texts()
        async with aiosqlite.connect('mechbot.db', timeout=10) as conn:
            async with conn.cursor() as cursor:
                await begin_immediate(conn)
                player = await get_snowball_player(cursor, interaction.guild_id, interaction.user.id)
                if player['normal_balls'] < WALL_COST:
                    await conn.rollback()
                    await self._send_action_error(interaction, _t(texts['errors']['not_enough_normal'], locale, needed=WALL_COST, have=player['normal_balls']))
                    return
                player['normal_balls'] -= WALL_COST
                player['wall_inventory'] += 1
                placed_now = _auto_place_wall(player)
                await save_snowball_player(cursor, player)
                await conn.commit()

        desc = _t(texts['wall']['bought'], locale, cost=WALL_COST)
        if placed_now:
            desc += "\n" + _localized(texts['wall']['placed'], locale)
        else:
            desc += "\n" + _t(texts['wall']['stored'], locale, count=player['wall_inventory'])
        desc += "\n\n" + _t(
            texts['wall']['status'],
            locale,
            status=_localized(texts['wall_status'][_wall_status_key(player['wall_durability'])], locale),
            stored=player['wall_inventory'],
            defense=_wall_defense(player['wall_durability']),
        )
        embed = discord.Embed(title=_localized(texts['wall']['title'], locale), description=desc, color=discord.Color.from_rgb(180, 210, 230))
        await self._send_action_result(interaction, embed, player, locale, image_name='wall.png')

    async def _do_eat_yellow(self, interaction, locale):
        texts = _texts()
        async with aiosqlite.connect('mechbot.db', timeout=10) as conn:
            async with conn.cursor() as cursor:
                await begin_immediate(conn)
                player = await get_snowball_player(cursor, interaction.guild_id, interaction.user.id)
                if player['yellow_balls'] < 1:
                    await conn.rollback()
                    await self._send_action_error(interaction, _localized(texts['errors']['no_yellow'], locale))
                    return
                player['yellow_balls'] -= 1
                await save_snowball_player(cursor, player)
                await conn.commit()

        liked = random.random() < 0.20
        lines_key = 'liked_lines' if liked else 'normal_lines'
        lines = texts['eat'].get(lines_key, {})
        choices = lines.get(locale, lines.get('en', ['...']))
        line = random.choice(choices)
        embed = discord.Embed(title=_localized(texts['eat']['title'], locale), description=line, color=discord.Color.from_rgb(255, 235, 120))
        await self._send_action_result(interaction, embed, player, locale, image_name='eat.png')

    async def _do_buy_shovel(self, interaction, locale):
        texts = _texts()
        async with aiosqlite.connect('mechbot.db', timeout=10) as conn:
            async with conn.cursor() as cursor:
                await begin_immediate(conn)
                player = await get_snowball_player(cursor, interaction.guild_id, interaction.user.id)
                if player['has_shovel']:
                    await conn.rollback()
                    await self._send_action_error(interaction, _localized(texts['errors']['already_has_shovel'], locale))
                    return
                if player['ice_balls'] < SHOVEL_COST_ICE:
                    await conn.rollback()
                    await self._send_action_error(interaction, _t(texts['errors']['not_enough_ice'], locale, needed=SHOVEL_COST_ICE, have=player['ice_balls']))
                    return
                player['ice_balls'] -= SHOVEL_COST_ICE
                player['has_shovel'] = 1
                await save_snowball_player(cursor, player)
                await conn.commit()

        embed = discord.Embed(
            title=_localized(texts['shovel']['title'], locale),
            description=_localized(texts['shovel']['bought'], locale),
            color=discord.Color.from_rgb(160, 230, 160),
        )
        await self._send_action_result(interaction, embed, player, locale, image_name='shovel.png')

    @snowball.command(
        name="action",
        description="Buy/use snowball actions (wall, eat yellow snowball, shovel)",
        description_localizations=_discord_localizations(_texts()['action']['description']),
    )
    async def action(self, ctx):
        await ctx.defer()
        locale = await _locale_for(ctx.author.id)
        texts = _texts()
        embed = discord.Embed(
            title=_localized(texts['action']['title'], locale),
            description=_t(texts['action']['body'], locale, wall_cost=WALL_COST, shovel_cost=SHOVEL_COST_ICE),
            color=discord.Color.from_rgb(140, 200, 255),
        )
        view = SnowballActionView(self, ctx.author.id, locale)
        await ctx.respond(embed=embed, view=view)

    @snowball.command(
        name="inventory",
        description="Show your snowball inventory (ephemeral)",
        description_localizations=_discord_localizations(_texts()['inventory']['description']),
    )
    async def inventory(self, ctx):
        await ctx.defer(ephemeral=True)
        locale = await _locale_for(ctx.author.id)
        texts = _texts()
        async with aiosqlite.connect('mechbot.db', timeout=10) as conn:
            async with conn.cursor() as cursor:
                player = await get_snowball_player(cursor, ctx.guild.id, ctx.author.id)

        total_power = _snowball_power(player['normal_balls'], player['yellow_balls'], player['ice_balls'])
        wall_def = _wall_defense(player['wall_durability'])
        wall_status = _localized(texts['wall_status'][_wall_status_key(player['wall_durability'])], locale)
        if player['wall_durability'] > 0:
            wall_info = _t(
                texts['inventory']['wall_info_active'],
                locale,
                status=wall_status,
                durability=player['wall_durability'],
                defense=wall_def
            )
        else:
            wall_info = _t(texts['inventory']['wall_info_none'], locale, status=wall_status)
        shovel = _localized(texts['inventory']['yes'], locale) if player['has_shovel'] else _localized(texts['inventory']['no'], locale)

        desc = _t(
            texts['inventory']['body'],
            locale,
            normal=player['normal_balls'],
            yellow=player['yellow_balls'],
            ice=player['ice_balls'],
            power=total_power,
            wall_info=wall_info,
            wall_inventory=player['wall_inventory'],
            shovel=shovel,
            points=player['points'],
        )
        embed = self._embed(_localized(texts['inventory']['title'], locale), desc, color=discord.Color.from_rgb(140, 200, 255))
        await ctx.respond(embed=embed, ephemeral=True)

    @snowball.command(
        name="stats",
        description="Show snowball stats for a player",
        description_localizations=_discord_localizations(_texts()['stats']['description']),
    )
    async def stats(
        self,
        ctx,
        user: discord.Option(
            discord.Member,
            description="Player to check (defaults to you)",
            description_localizations=_discord_localizations(_texts()['stats']['options']['user']),
            default=None,
        ),
    ):
        await ctx.defer()
        locale = await _locale_for(ctx.author.id)
        texts = _texts()
        target = user or ctx.author
        async with aiosqlite.connect('mechbot.db', timeout=10) as conn:
            async with conn.cursor() as cursor:
                player = await get_snowball_player(cursor, ctx.guild.id, target.id)
                unique_targets = await get_snowball_unique_target_count(cursor, ctx.guild.id, target.id)
                rank, total_ranked, _ = await get_snowball_rank(cursor, ctx.guild.id, target.id)

        attacks = player['attacks_count']
        wins = player['wins']
        losses = player['losses']
        win_ratio = f"{(wins / attacks * 100):.1f}%" if attacks > 0 else "N/A"
        rank_text = f"#{rank}" if rank else _localized(texts['stats']['unranked'], locale)

        desc = _t(
            texts['stats']['body'],
            locale,
            gathered=player['gathered_total'],
            thrown=player['thrown_total'],
            attacks=attacks,
            unique_targets=unique_targets,
            wins=wins,
            losses=losses,
            win_ratio=win_ratio,
            points=player['points'],
            rank=rank_text,
        )
        embed = self._embed(_t(texts['stats']['title'], locale, name=_name(target)), desc,
                            color=discord.Color.from_rgb(120, 190, 255))
        embed.set_thumbnail(url=_avatar_url(target))
        await ctx.respond(embed=embed)

    @snowball.command(
        name="leaderboard",
        description="Show the snowball ranking leaderboard",
        description_localizations=_discord_localizations(_texts()['leaderboard']['description']),
    )
    async def leaderboard(self, ctx):
        await ctx.defer()
        locale = await _locale_for(ctx.author.id)
        texts = _texts()
        async with aiosqlite.connect('mechbot.db', timeout=10) as conn:
            async with conn.cursor() as cursor:
                rows = await get_snowball_leaderboard(cursor, ctx.guild.id)

        if not rows:
            await ctx.respond(_localized(texts['leaderboard']['empty'], locale), ephemeral=True)
            return

        lines = []
        for index, row in enumerate(rows[:15], start=1):
            lines.append(_t(
                texts['leaderboard']['line'],
                locale,
                place=index,
                user_id=row['user_id'],
                points=row['points'],
                wins=row['wins'],
                losses=row['losses']
            ))
        embed = self._embed(
            _localized(texts['leaderboard']['title'], locale),
            "\n".join(lines),
            color=discord.Color.from_rgb(255, 215, 120),
        )
        await ctx.respond(embed=embed, allowed_mentions=NO_MENTIONS)

    @snowball.command(
        name="admin_set",
        description="(Admin) Set a user's snowball inventory/items",
    )
    async def admin_set(
        self,
        ctx,
        user: discord.Option(discord.Member, description="User to edit", required=True),
        normal: discord.Option(int, description="Normal snowballs", required=False, min_value=0),
        yellow: discord.Option(int, description="Yellow snowballs", required=False, min_value=0),
        ice: discord.Option(int, description="Ice cubes", required=False, min_value=0),
        has_shovel: discord.Option(bool, description="Has plastic shovel", required=False),
        wall_inventory: discord.Option(int, description="Stored walls", required=False, min_value=0),
        wall_durability: discord.Option(int, description="Placed wall durability (0-5)", required=False, min_value=0, max_value=5),
        points: discord.Option(int, description="Ranking points", required=False, min_value=0),
    ):
        if not await self.bot.is_owner(ctx.author):
            await ctx.respond("Owner only.", ephemeral=True)
            return
        await ctx.defer(ephemeral=True)
        async with aiosqlite.connect('mechbot.db', timeout=10) as conn:
            async with conn.cursor() as cursor:
                await begin_immediate(conn)
                player = await get_snowball_player(cursor, ctx.guild.id, user.id)
                if normal is not None:
                    player['normal_balls'] = normal
                if yellow is not None:
                    player['yellow_balls'] = yellow
                if ice is not None:
                    player['ice_balls'] = ice
                if has_shovel is not None:
                    player['has_shovel'] = 1 if has_shovel else 0
                if wall_inventory is not None:
                    player['wall_inventory'] = wall_inventory
                if wall_durability is not None:
                    player['wall_durability'] = wall_durability
                if points is not None:
                    player['points'] = points
                await save_snowball_player(cursor, player)
                await conn.commit()

        await ctx.respond(
            f"Updated {user.mention}: normal={player['normal_balls']}, yellow={player['yellow_balls']}, "
            f"ice={player['ice_balls']}, shovel={bool(player['has_shovel'])}, "
            f"wall_inventory={player['wall_inventory']}, wall_durability={player['wall_durability']}, points={player['points']}",
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )


    async def _do_admin_reset(self, interaction, locale):
        await interaction.response.defer(ephemeral=True)
        async with aiosqlite.connect('mechbot.db', timeout=10) as conn:
            async with conn.cursor() as cursor:
                await begin_immediate(conn)
                await reset_snowball_data(cursor)
                await conn.commit()
        await interaction.followup.send(
            _localized(_texts()['admin_reset']['success'], locale), ephemeral=True
        )

    @snowball.command(
        name="admin_reset",
        description="(Owner) Reset all snowball stats, leaderboards, and inventories",
        description_localizations=_discord_localizations(_texts()['admin_reset']['description']),
    )
    async def admin_reset(self, ctx):
        if not await self.bot.is_owner(ctx.author):
            locale = await _locale_for(ctx.author.id)
            await ctx.respond(_localized(_texts()['admin_reset']['denied'], locale), ephemeral=True)
            return
        locale = await _locale_for(ctx.author.id)
        view = SnowballResetView(self, ctx.author.id, locale)
        await ctx.respond(
            _localized(_texts()['admin_reset']['prompt'], locale), ephemeral=True, view=view
        )

    @snowball.command(
        name="admin_shield",
        description="(Owner) Grant a snowball shield to a user",
        description_localizations=_discord_localizations(_texts()['admin_shield']['description']),
    )
    async def admin_shield(
        self,
        ctx,
        user: discord.Option(
            discord.Member,
            description="User to shield",
            description_localizations=_discord_localizations(_texts()['admin_shield']['options']['user']),
            required=True,
        ),
        minutes: discord.Option(
            int,
            description="Shield duration in minutes",
            description_localizations=_discord_localizations(_texts()['admin_shield']['options']['minutes']),
            required=True,
            min_value=1,
        ),
    ):
        if not await self.bot.is_owner(ctx.author):
            locale = await _locale_for(ctx.author.id)
            await ctx.respond(_localized(_texts()['admin_shield']['denied'], locale), ephemeral=True)
            return
        await ctx.defer(ephemeral=True)
        locale = await _locale_for(ctx.author.id)
        now = _now()
        shield_until = now + timedelta(minutes=minutes)

        async with aiosqlite.connect('mechbot.db', timeout=10) as conn:
            async with conn.cursor() as cursor:
                await begin_immediate(conn)
                player = await get_snowball_player(cursor, ctx.guild.id, user.id)
                player['shield_until'] = _fmt_dt(shield_until)
                await save_snowball_player(cursor, player)
                await conn.commit()

        await ctx.respond(
            _t(
                _texts()['admin_shield']['success'],
                locale,
                user=user.mention,
                minutes=minutes,
                timestamp=f"<t:{int(shield_until.timestamp())}:R>",
            ),
            ephemeral=True,
            allowed_mentions=NO_MENTIONS,
        )


def setup(bot):
    bot.add_cog(Snowball(bot))
