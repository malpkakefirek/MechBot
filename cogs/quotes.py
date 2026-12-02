"""Stylized quote images, stored per guild."""
import asyncio
import random
import re

import aiosqlite
import discord
from discord.commands import SlashCommandGroup
from discord.ext import commands

from handle_database import (
    add_quote,
    delete_quote,
    get_locale,
    get_quote,
    get_quote_channel,
    get_random_quote,
    set_quote_channel,
)
from my_utils import NO_MENTIONS, TRANSLATIONS
from quote_image import COLOR_NAMES, STYLES, render_quote_image


def _quote_texts():
    return TRANSLATIONS['quote']


def _localized(texts, locale):
    if isinstance(texts, dict):
        return texts.get(locale, texts.get('en', texts.get('pl', '')))
    return texts


def _discord_localizations(texts):
    """Translate internal locale keys to Discord's locale codes."""
    if not isinstance(texts, dict):
        return texts
    locale_codes = {'en': 'en-US', 'pl': 'pl'}
    return {locale_codes.get(key, key): value for key, value in texts.items()}


async def _locale_for(user_id):
    async with aiosqlite.connect('mechbot.db', timeout=10) as conn:
        async with conn.cursor() as cursor:
            return await get_locale(cursor, user_id)


_QUOTE_ID_RE = re.compile(r'#(\d+)')
_REMOVE_QUOTE_CUSTOM_ID = 'quote_remove'


def _quote_id_from_message(message):
    """Read the quote id from a quote embed title (localized titles included)."""
    if message is None:
        return None
    for embed in getattr(message, 'embeds', None) or []:
        match = _QUOTE_ID_RE.search(getattr(embed, 'title', '') or '')
        if match:
            return int(match.group(1))
    return None


def _can_remove_quote(quote, user):
    if user is None or not hasattr(user, 'id'):
        return False

    permissions = getattr(user, 'guild_permissions', None)
    if permissions is None:
        permissions = getattr(user, 'permissions', None)
    if permissions is not None and getattr(permissions, 'administrator', False):
        return True

    if user.id == quote['creator_id']:
        return True
    return quote['quoted_user_id'] is not None and user.id == quote['quoted_user_id']


def _user_mention(user):
    return getattr(user, 'mention', None) or f"<@{user.id}>"


class QuoteRemovalButton(discord.ui.Button):
    """Persistent button that removes the quote shown in the message."""

    def __init__(self, locale):
        texts = _quote_texts()
        super().__init__(
            label=_localized(texts['button']['remove'], locale),
            style=discord.ButtonStyle.danger,
            custom_id=_REMOVE_QUOTE_CUSTOM_ID,
        )

    async def callback(self, interaction):
        texts = _quote_texts()
        user = getattr(interaction, 'user', None) or getattr(interaction, 'author', None)
        locale = await _locale_for(getattr(user, 'id', 0)) if user is not None else 'en'
        quote_id = _quote_id_from_message(getattr(interaction, 'message', None))
        guild = getattr(interaction, 'guild', None)

        if quote_id is None or guild is None:
            await interaction.response.send_message(
                _localized(texts['errors']['invalid_quote'], locale), ephemeral=True
            )
            return

        async with aiosqlite.connect('mechbot.db', timeout=10) as conn:
            async with conn.cursor() as cursor:
                quote = await get_quote(cursor, quote_id, guild.id)

                if quote is None:
                    await interaction.response.send_message(
                        _localized(texts['errors']['already_removed'], locale),
                        ephemeral=True,
                    )
                    return

                if not _can_remove_quote(quote, user):
                    await interaction.response.send_message(
                        _localized(texts['errors']['no_permission'], locale),
                        ephemeral=True,
                    )
                    return

                async with conn.execute("BEGIN IMMEDIATE") as write_cursor:
                    removed = await delete_quote(write_cursor, quote_id, guild.id)
                await conn.commit()

        if not removed:
            await interaction.response.send_message(
                _localized(texts['errors']['already_removed'], locale), ephemeral=True
            )
            return

        notice = _localized(texts['embed']['removal_notice'], locale) % (
            quote_id,
            _user_mention(user),
        )
        await interaction.response.send_message(notice, allowed_mentions=NO_MENTIONS)

        message = getattr(interaction, 'message', None)
        if message is not None:
            try:
                await message.delete()
            except Exception:
                pass


class QuoteRemovalView(discord.ui.View):
    """Persistent view carrying the Remove Quote button."""

    def __init__(self, locale='en'):
        super().__init__(timeout=None)
        self.add_item(QuoteRemovalButton(locale))


def _member_details(member):
    """Return (user_id, display_name, username, avatar_url) for a user/member."""
    display_name = getattr(member, 'display_name', None) or getattr(member, 'name', str(member))
    username = getattr(member, 'name', None)
    avatar_url = member.display_avatar.url
    return member.id, display_name, username, avatar_url


def _custom_details(guild):
    icon_url = guild.icon.url if guild and guild.icon else None
    return None, None, icon_url


async def _quote_file(quote):
    buffer = await render_quote_image(
        quote['avatar_url'],
        quote['quoted_name'],
        quote['quoted_username'],
        quote['text'],
        style=quote.get('style', 'left'),
        color=quote.get('color', 'gold'),
    )
    return discord.File(buffer, filename='quote.png')


def _quote_embed(quote, locale):
    texts = _quote_texts()
    embed_texts = texts['embed']
    embed = discord.Embed(
        title=_localized(embed_texts['title'], locale) % quote['id'],
        color=discord.Color.blurple(),
    )
    if quote['message_link']:
        description = _localized(embed_texts['link'], locale) % quote['message_link']
    else:
        description = _localized(embed_texts['creator'], locale) % f"<@{quote['creator_id']}>"
        if quote['comment']:
            description += "\n" + _localized(embed_texts['comment'], locale) % quote['comment']
    embed.description = description
    embed.set_image(url='attachment://quote.png')
    return embed


async def _store_quote(
    guild_id,
    quoted_user_id,
    quoted_name,
    quoted_username,
    avatar_url,
    text,
    creator_id,
    comment,
    message_link,
    style,
    color,
):
    async with aiosqlite.connect('mechbot.db', timeout=10) as conn:
        async with conn.cursor() as cursor:
            channel_id = await get_quote_channel(cursor, guild_id)
        async with conn.execute("BEGIN IMMEDIATE") as cursor:
            quote_id = await add_quote(
                cursor,
                guild_id,
                quoted_user_id,
                quoted_name,
                quoted_username,
                avatar_url,
                text,
                creator_id,
                comment,
                message_link,
                style,
                color,
            )
        await conn.commit()
    return quote_id, channel_id


class Quotes(discord.Cog):
    """Create, store and browse stylized quotes."""

    def __init__(self, bot):
        self.bot = bot
        self._view_registered = False
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            bot.add_view(QuoteRemovalView())
            self._view_registered = True
        print(f"** SUCCESSFULLY LOADED {__name__} **")

    @commands.Cog.listener()
    async def on_ready(self):
        if not self._view_registered:
            self.bot.add_view(QuoteRemovalView())
            self._view_registered = True

    quote_system = SlashCommandGroup(
        "quote",
        description="Create and browse stylized quotes",
        description_localizations=_discord_localizations(
            _quote_texts()['group']['description']
        ),
        guild_only=True,
    )

    async def _create_and_post(
        self,
        ctx,
        *,
        text,
        quoted_user_id,
        quoted_name,
        quoted_username,
        avatar_url,
        comment=None,
        message_link=None,
        confirmation_texts=None,
    ):
        locale = await _locale_for(ctx.author.id)
        style = random.choice(STYLES)
        color = random.choice(COLOR_NAMES)
        quote_id, channel_id = await _store_quote(
            ctx.guild.id,
            quoted_user_id,
            quoted_name,
            quoted_username,
            avatar_url,
            text,
            ctx.author.id,
            comment,
            message_link,
            style,
            color,
        )

        target = ctx.guild.get_channel(channel_id) if channel_id else None
        if target is None:
            target = ctx.channel

        quote = {
            'id': quote_id,
            'quoted_name': quoted_name,
            'quoted_username': quoted_username,
            'avatar_url': avatar_url,
            'text': text,
            'creator_id': ctx.author.id,
            'comment': comment,
            'message_link': message_link,
            'style': style,
            'color': color,
        }
        file = await _quote_file(quote)
        embed = _quote_embed(quote, locale)
        posted = await target.send(
            file=file,
            embed=embed,
            view=QuoteRemovalView(locale),
            allowed_mentions=NO_MENTIONS,
        )

        if confirmation_texts is not None:
            confirmation = _localized(confirmation_texts, locale) % (
                quote_id, posted.jump_url
            )
            await ctx.respond(confirmation, ephemeral=True)
        return quote_id

    @quote_system.command(
        name="create",
        description="Create a stylized quote",
        description_localizations=_discord_localizations(
            _quote_texts()['create']['description']
        ),
    )
    async def quote_create(
        self,
        ctx,
        text: discord.Option(
            str,
            description="Text of the quote",
            description_localizations=_discord_localizations(
                _quote_texts()['create']['options']['text']
            ),
            required=True,
        ),
        user: discord.Option(
            discord.Member,
            description="Member the quote comes from (defaults to you)",
            description_localizations=_discord_localizations(
                _quote_texts()['create']['options']['user']
            ),
            default=None,
        ),
        custom_name: discord.Option(
            str,
            description="Custom quoted person instead of a member",
            description_localizations=_discord_localizations(
                _quote_texts()['create']['options']['custom_name']
            ),
            default=None,
        ),
        comment: discord.Option(
            str,
            description="Optional comment shown under the quote",
            description_localizations=_discord_localizations(
                _quote_texts()['create']['options']['comment']
            ),
            default=None,
        ),
    ):
        await ctx.defer(ephemeral=True)
        texts = _quote_texts()
        locale = await _locale_for(ctx.author.id)
        if user is not None and custom_name is not None:
            await ctx.respond(
                _localized(texts['errors']['ambiguous_author'], locale), ephemeral=True
            )
            return

        if user is not None:
            quoted_user_id, quoted_name, quoted_username, avatar_url = _member_details(user)
        elif custom_name is not None:
            quoted_user_id, quoted_username, avatar_url = _custom_details(ctx.guild)
            quoted_name = custom_name
        else:
            quoted_user_id, quoted_name, quoted_username, avatar_url = _member_details(ctx.author)

        await self._create_and_post(
            ctx,
            text=text,
            quoted_user_id=quoted_user_id,
            quoted_name=quoted_name,
            quoted_username=quoted_username,
            avatar_url=avatar_url,
            comment=comment,
            confirmation_texts=texts['create']['texts']['confirmation'],
        )

    @quote_system.command(
        name="get",
        description="Get a quote by its id",
        description_localizations=_discord_localizations(
            _quote_texts()['get']['description']
        ),
    )
    async def quote_get(
        self,
        ctx,
        quote_id: discord.Option(
            int,
            description="Id of the quote",
            description_localizations=_discord_localizations(
                _quote_texts()['get']['options']['id']
            ),
            required=True,
            min_value=1,
        ),
    ):
        await ctx.defer()
        locale = await _locale_for(ctx.author.id)
        async with aiosqlite.connect('mechbot.db', timeout=10) as conn:
            async with conn.cursor() as cursor:
                quote = await get_quote(cursor, quote_id, ctx.guild.id)

        if quote is None:
            await ctx.respond(
                _localized(_quote_texts()['errors']['not_found'], locale) % quote_id,
                ephemeral=True,
            )
            return

        file = await _quote_file(quote)
        await ctx.respond(
            file=file,
            embed=_quote_embed(quote, locale),
            view=QuoteRemovalView(locale),
        )

    @quote_system.command(
        name="random",
        description="Get a random quote from this server",
        description_localizations=_discord_localizations(
            _quote_texts()['random']['description']
        ),
    )
    async def quote_random(
        self,
        ctx,
        user: discord.Option(
            discord.Member,
            name="user",
            description="Only show quotes from this member",
            description_localizations=_discord_localizations(
                _quote_texts()['random']['options']['user']
            ),
            default=None,
        ),
    ):
        await ctx.defer()
        locale = await _locale_for(ctx.author.id)
        async with aiosqlite.connect('mechbot.db', timeout=10) as conn:
            async with conn.cursor() as cursor:
                quote = await get_random_quote(
                    cursor, ctx.guild.id, user.id if user else None
                )

        if quote is None:
            errors = _quote_texts()['errors']
            if user is None:
                message = _localized(errors['no_quotes'], locale)
            else:
                message = _localized(errors['no_user_quotes'], locale) % user.mention
            await ctx.respond(message, ephemeral=True)
            return

        file = await _quote_file(quote)
        await ctx.respond(
            file=file,
            embed=_quote_embed(quote, locale),
            view=QuoteRemovalView(locale),
        )

    @quote_system.command(
        name="set_channel",
        description="Set the channel where quotes are posted (admin only)",
        description_localizations=_discord_localizations(
            _quote_texts()['set_channel']['description']
        ),
        guild_only=True,
    )
    @commands.has_permissions(administrator=True)
    async def quote_set_channel(
        self,
        ctx,
        channel: discord.Option(
            discord.abc.GuildChannel,
            description="Quote channel (this channel by default)",
            description_localizations=_discord_localizations(
                _quote_texts()['set_channel']['options']['channel']
            ),
            default=None,
        ),
    ):
        await ctx.defer(ephemeral=True)
        if channel is None:
            channel = ctx.channel

        async with aiosqlite.connect('mechbot.db', timeout=10) as conn:
            async with conn.cursor() as cursor:
                await set_quote_channel(cursor, ctx.guild.id, channel.id)
            await conn.commit()

        locale = await _locale_for(ctx.author.id)
        response = _localized(_quote_texts()['set_channel']['texts']['response'], locale)
        await ctx.respond(response % channel.mention, ephemeral=True)

    @commands.message_command(
        name="Quote message",
        name_localizations=_discord_localizations(
            _quote_texts()['context']['name']
        ),
    )
    async def quote_message(self, ctx, message: discord.Message):
        await ctx.defer(ephemeral=True)
        texts = _quote_texts()
        locale = await _locale_for(ctx.author.id)

        if not message.content.strip():
            await ctx.respond(
                _localized(texts['errors']['no_text'], locale), ephemeral=True
            )
            return

        member = ctx.guild.get_member(message.author.id) or message.author
        quoted_user_id, quoted_name, quoted_username, avatar_url = _member_details(member)

        await self._create_and_post(
            ctx,
            text=message.content,
            quoted_user_id=quoted_user_id,
            quoted_name=quoted_name,
            quoted_username=quoted_username,
            avatar_url=avatar_url,
            message_link=message.jump_url,
            confirmation_texts=texts['context']['confirmation'],
        )


def setup(bot):
    bot.add_cog(Quotes(bot))
