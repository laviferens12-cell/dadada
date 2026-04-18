import asyncio
import datetime as dt
import io
import os
from dataclasses import dataclass
from typing import Dict, List, Optional

import discord
from discord.ext import commands
from dotenv import load_dotenv

load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN", "").strip()

DEFAULT_TICKET_CATEGORY_NAME = "Tickets"
DEFAULT_LOG_CHANNEL_NAME = "ticket-logs"
DEFAULT_SUPPORT_ROLE_NAME = "Support"
DEFAULT_TRANSCRIPTS_CHANNEL_NAME = "transcripts"
TICKET_CREATE_COOLDOWN_SECONDS = 5

intents = discord.Intents.default()
intents.guilds = True
intents.members = True
intents.message_content = True

bot = commands.Bot(command_prefix="!", intents=intents)

@dataclass
class GuildConfig:
    ticket_category_name: str = DEFAULT_TICKET_CATEGORY_NAME
    log_channel_name: str = DEFAULT_LOG_CHANNEL_NAME
    support_role_name: str = DEFAULT_SUPPORT_ROLE_NAME
    transcripts_channel_name: str = DEFAULT_TRANSCRIPTS_CHANNEL_NAME

guild_configs: Dict[int, GuildConfig] = {}
open_ticket_cooldowns: Dict[int, float] = {}
ticket_counter: int = 0

TICKET_TYPES = [
    ("שאלה", "❓", "יש לך שאלה כללית?"),
    ("קנייה", "💰", "קשור לרכישה, תשלום או הזמנה."),
    ("בעיה", "⚠️", "יש לך תקלה, באג או בעיה?"),
    ("קבלה לצוות", "🛠️", "בקשה להצטרף לצוות או לדבר עם הנהלה."),
]

TICKET_TYPE_EMOJIS = {name: emoji for name, emoji, _ in TICKET_TYPES}

COLOR_PANEL = discord.Color.blurple()
COLOR_INFO = discord.Color.teal()
COLOR_SUCCESS = discord.Color.green()
COLOR_WARNING = discord.Color.orange()
COLOR_DANGER = discord.Color.red()
COLOR_NEUTRAL = discord.Color.dark_grey()

def get_guild_config(guild: discord.Guild) -> GuildConfig:
    if guild.id not in guild_configs:
        guild_configs[guild.id] = GuildConfig()
    return guild_configs[guild.id]

def is_staff_member(member: discord.Member, support_role_name: str) -> bool:
    if member.guild_permissions.administrator:
        return True
    return any(role.name.lower() == support_role_name.lower() for role in member.roles)

def current_ts() -> float:
    return dt.datetime.utcnow().timestamp()

def parse_topic(topic: Optional[str]) -> Dict[str, str]:
    data: Dict[str, str] = {}
    if not topic:
        return data
    for part in topic.split(";"):
        if "=" in part:
            key, value = part.split("=", 1)
            data[key.strip()] = value.strip()
    return data

def build_ticket_topic(ticket_id: int, ticket_type: str, opener_id: int, status: str = "open", claimed_by: str = "") -> str:
    parts = [
        f"ticket_id={ticket_id}",
        f"ticket_type={ticket_type}",
        f"opener_id={opener_id}",
        f"status={status}",
    ]
    if claimed_by:
        parts.append(f"claimed_by={claimed_by}")
    return ";".join(parts)

def ticket_channel_name(ticket_id: int, opener: discord.Member) -> str:
    slug = opener.name.lower().replace(" ", "-")
    return f"ticket-{ticket_id}-{slug}"[:90]

async def ensure_category(guild: discord.Guild, name: str) -> discord.CategoryChannel:
    category = discord.utils.get(guild.categories, name=name)
    if category is None:
        category = await guild.create_category(name=name, reason="Ticket system setup")
    return category

async def ensure_text_channel(guild: discord.Guild, name: str) -> discord.TextChannel:
    channel = discord.utils.get(guild.text_channels, name=name)
    if channel is None:
        channel = await guild.create_text_channel(name=name)
    return channel

def me_member(guild: discord.Guild) -> Optional[discord.Member]:
    if guild.me is not None:
        return guild.me
    if bot.user is not None:
        return guild.get_member(bot.user.id)
    return None

async def get_log_channel(guild: discord.Guild) -> Optional[discord.TextChannel]:
    cfg = get_guild_config(guild)
    channel = discord.utils.get(guild.text_channels, name=cfg.log_channel_name)
    if channel is None:
        try:
            category = await ensure_category(guild, cfg.ticket_category_name)
            channel = await guild.create_text_channel(cfg.log_channel_name, category=category)
        except discord.Forbidden:
            return None
    return channel

async def get_transcripts_channel(guild: discord.Guild) -> Optional[discord.TextChannel]:
    cfg = get_guild_config(guild)
    channel = discord.utils.get(guild.text_channels, name=cfg.transcripts_channel_name)
    if channel is None:
        try:
            category = await ensure_category(guild, cfg.ticket_category_name)
            channel = await guild.create_text_channel(cfg.transcripts_channel_name, category=category)
        except discord.Forbidden:
            return None
    return channel

async def safe_reply(interaction: discord.Interaction, content: str, ephemeral: bool = True):
    if interaction.response.is_done():
        return await interaction.followup.send(content, ephemeral=ephemeral)
    return await interaction.response.send_message(content, ephemeral=ephemeral)

def build_panel_embed() -> discord.Embed:
    embed = discord.Embed(
        title="🎟️ מערכת טיקטים",
        description="בחר סוג טיקט מהתפריט למטה. לפני פתיחת הטיקט תופיע שאלה קצרה.",
        color=COLOR_PANEL,
    )
    for name, emoji, desc in TICKET_TYPES:
        embed.add_field(name=f"{emoji} {name}", value=desc, inline=False)
    embed.set_footer(text="Ticket System")
    return embed

def build_opened_embed(ticket_id: int, ticket_type: str, opener: discord.Member, question: str) -> discord.Embed:
    embed = discord.Embed(
        title=f"{TICKET_TYPE_EMOJIS.get(ticket_type, '🎫')} Ticket #{ticket_id} - {ticket_type}",
        description="טיקט חדש נפתח בהצלחה.",
        color=COLOR_SUCCESS,
        timestamp=dt.datetime.utcnow(),
    )
    embed.add_field(name="משתמש", value=f"{opener.mention} (`{opener.id}`)", inline=False)
    embed.add_field(name="סוג", value=ticket_type, inline=True)
    embed.add_field(name="סטטוס", value="Open", inline=True)
    embed.add_field(name="שאלה / פירוט", value=question[:1024], inline=False)
    embed.set_thumbnail(url=opener.display_avatar.url)
    return embed

def build_status_embed(title: str, description: str, color: discord.Color) -> discord.Embed:
    return discord.Embed(title=title, description=description, color=color, timestamp=dt.datetime.utcnow())

def build_log_embed(title: str, description: str, color: discord.Color) -> discord.Embed:
    return discord.Embed(title=title, description=description, color=color, timestamp=dt.datetime.utcnow())

async def generate_transcript(channel: discord.TextChannel) -> bytes:
    lines: List[str] = []
    async for msg in channel.history(limit=None, oldest_first=True):
        ts = msg.created_at.strftime("%Y-%m-%d %H:%M:%S UTC")
        author = f"{msg.author} ({msg.author.id})"
        content = msg.content.replace("\n", "\\n")
        extras = []
        if msg.attachments:
            extras.append("attachments=" + ", ".join(a.url for a in msg.attachments))
        if msg.embeds:
            extras.append(f"embeds={len(msg.embeds)}")
        suffix = f" | {' | '.join(extras)}" if extras else ""
        lines.append(f"[{ts}] {author}: {content}{suffix}")
    return "\n".join(lines).encode("utf-8")

class TicketQuestionModal(discord.ui.Modal):
    def __init__(self, ticket_type: str):
        super().__init__(title=f"טיקט - {ticket_type}")
        self.ticket_type = ticket_type
        self.question = discord.ui.TextInput(
            label="רשום את הפירוט שלך",
            style=discord.TextStyle.paragraph,
            placeholder="תכתוב כאן מה אתה צריך",
            required=True,
            max_length=1000,
        )
        self.add_item(self.question)

    async def on_submit(self, interaction: discord.Interaction):
        if interaction.guild is None:
            return await safe_reply(interaction, "הפקודה עובדת רק בשרת.", ephemeral=True)

        if not isinstance(interaction.user, discord.Member):
            return await safe_reply(interaction, "לא ניתן לזהות את המשתמש.", ephemeral=True)

        guild = interaction.guild
        cfg = get_guild_config(guild)
        member = interaction.user

        last_open = open_ticket_cooldowns.get(member.id, 0.0)
        now = current_ts()
        if now - last_open < TICKET_CREATE_COOLDOWN_SECONDS:
            remaining = int(TICKET_CREATE_COOLDOWN_SECONDS - (now - last_open))
            return await safe_reply(interaction, f"יש לך cooldown של {remaining} שניות לפני פתיחת טיקט נוסף.", ephemeral=True)
        open_ticket_cooldowns[member.id] = now

        support_role = discord.utils.get(guild.roles, name=cfg.support_role_name)
        category = await ensure_category(guild, cfg.ticket_category_name)

        global ticket_counter
        ticket_counter += 1
        ticket_id = ticket_counter

        me = me_member(guild)
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            member: discord.PermissionOverwrite(view_channel=True, send_messages=True, attach_files=True, embed_links=True, read_message_history=True),
        }
        if me is not None:
            overwrites[me] = discord.PermissionOverwrite(view_channel=True, send_messages=True, attach_files=True, embed_links=True, read_message_history=True, manage_channels=True, manage_messages=True)
        if support_role:
            overwrites[support_role] = discord.PermissionOverwrite(view_channel=True, send_messages=True, attach_files=True, embed_links=True, read_message_history=True)

        channel = await guild.create_text_channel(
            name=ticket_channel_name(ticket_id, member),
            category=category,
            overwrites=overwrites,
            topic=build_ticket_topic(ticket_id, self.ticket_type, member.id, status="open"),
            reason=f"Ticket opened by {member} ({member.id})",
        )

        await channel.send(
            content=f"{member.mention}" + (f" {support_role.mention}" if support_role else ""),
            embed=build_opened_embed(ticket_id, self.ticket_type, member, self.question.value),
            view=TicketControlView(),
        )

        log_channel = await get_log_channel(guild)
        if log_channel:
            await log_channel.send(embed=build_log_embed("🟦 Ticket opened", f"**User:** {member.mention} (`{member.id}`)\n**Type:** {self.ticket_type}\n**Channel:** {channel.mention}\n**Question:** {self.question.value[:1024]}", COLOR_INFO))

        await safe_reply(interaction, f"הטיקט נפתח: {channel.mention}", ephemeral=True)

class TicketSelect(discord.ui.Select):
    def __init__(self):
        options = [
            discord.SelectOption(label=name, emoji=emoji, description=desc, value=name)
            for name, emoji, desc in TICKET_TYPES
        ]
        super().__init__(placeholder="בחר סוג טיקט...", min_values=1, max_values=1, options=options)

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.send_modal(TicketQuestionModal(self.values[0]))

class TicketPanelView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(TicketSelect())

class TicketControlView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="Claim", style=discord.ButtonStyle.primary, emoji="🧑‍💼")
    async def claim(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            return await safe_reply(interaction, "לא ניתן לבצע פעולה זו.", ephemeral=True)

        cfg = get_guild_config(interaction.guild)
        if not is_staff_member(interaction.user, cfg.support_role_name):
            return await safe_reply(interaction, "רק צוות יכול לבצע Claim.", ephemeral=True)

        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel):
            return await safe_reply(interaction, "ערוץ לא תקין.", ephemeral=True)

        topic = parse_topic(channel.topic)
        opener_id = topic.get("opener_id", "0")
        current_topic = channel.topic or ""
        if "claimed_by=" not in current_topic:
            await channel.edit(topic=current_topic + f";claimed_by={interaction.user.id}")

        await interaction.response.send_message(embed=build_status_embed("Claimed", f"הטיקט נלקח על ידי {interaction.user.mention}.", COLOR_WARNING))

        log_channel = await get_log_channel(interaction.guild)
        if log_channel:
            await log_channel.send(embed=build_log_embed("🟨 Ticket claimed", f"**Staff:** {interaction.user.mention}\n**Channel:** {channel.mention}\n**Opener ID:** `{opener_id}`", COLOR_WARNING))

    @discord.ui.button(label="Reopen", style=discord.ButtonStyle.secondary, emoji="🔁")
    async def reopen(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            return await safe_reply(interaction, "לא ניתן לבצע פעולה זו.", ephemeral=True)

        cfg = get_guild_config(interaction.guild)
        if not is_staff_member(interaction.user, cfg.support_role_name):
            return await safe_reply(interaction, "רק צוות יכול לפתוח מחדש טיקט.", ephemeral=True)

        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel):
            return await safe_reply(interaction, "ערוץ לא תקין.", ephemeral=True)

        topic = parse_topic(channel.topic)
        ticket_id = int(topic.get("ticket_id", "0") or 0)
        ticket_type = topic.get("ticket_type", "Unknown")
        opener_id = int(topic.get("opener_id", "0") or 0)

        opener = interaction.guild.get_member(opener_id) if opener_id else None
        if opener:
            await channel.set_permissions(opener, view_channel=True, send_messages=True, attach_files=True, embed_links=True, read_message_history=True)

        await channel.edit(topic=build_ticket_topic(ticket_id, ticket_type, opener_id, status="open", claimed_by=topic.get("claimed_by", "")))

        await interaction.response.send_message(embed=build_status_embed("Reopened", f"הטיקט נפתח מחדש על ידי {interaction.user.mention}.", COLOR_INFO))

        log_channel = await get_log_channel(interaction.guild)
        if log_channel:
            await log_channel.send(embed=build_log_embed("🔁 Ticket reopened", f"**Staff:** {interaction.user.mention}\n**Channel:** {channel.mention}", COLOR_INFO))

    @discord.ui.button(label="Transcript", style=discord.ButtonStyle.success, emoji="📄")
    async def transcript(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            return await safe_reply(interaction, "לא ניתן לבצע פעולה זו.", ephemeral=True)

        cfg = get_guild_config(interaction.guild)
        if not is_staff_member(interaction.user, cfg.support_role_name):
            return await safe_reply(interaction, "רק צוות יכול להפיק transcript.", ephemeral=True)

        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel):
            return await safe_reply(interaction, "ערוץ לא תקין.", ephemeral=True)

        await interaction.response.defer(ephemeral=True, thinking=True)

        data = await generate_transcript(channel)
        file = discord.File(io.BytesIO(data), filename=f"{channel.name}-transcript.txt")

        transcripts_channel = await get_transcripts_channel(interaction.guild)
        if transcripts_channel:
            await transcripts_channel.send(content=f"Transcript for {channel.mention} by {interaction.user.mention}", file=file)
            await interaction.followup.send(f"Transcript נשלח ל-{transcripts_channel.mention}.", ephemeral=True)
        else:
            await interaction.followup.send(content="Transcript:", file=file, ephemeral=True)

    @discord.ui.button(label="Close", style=discord.ButtonStyle.danger, emoji="🔒")
    async def close(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.guild is None or not isinstance(interaction.user, discord.Member):
            return await safe_reply(interaction, "לא ניתן לבצע פעולה זו.", ephemeral=True)

        cfg = get_guild_config(interaction.guild)
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel):
            return await safe_reply(interaction, "ערוץ לא תקין.", ephemeral=True)

        topic = parse_topic(channel.topic)
        opener_id = int(topic.get("opener_id", "0") or 0)
        opener = interaction.guild.get_member(opener_id) if opener_id else None

        can_close = is_staff_member(interaction.user, cfg.support_role_name) or (opener is not None and opener.id == interaction.user.id)
        if not can_close:
            return await safe_reply(interaction, "אין לך הרשאה לסגור טיקט.", ephemeral=True)

        await interaction.response.send_message(embed=build_status_embed("Closing", "הטיקט ייסגר בעוד 5 שניות.", COLOR_DANGER))
        await asyncio.sleep(5)

        log_channel = await get_log_channel(interaction.guild)
        if log_channel:
            await log_channel.send(embed=build_log_embed("🔒 Ticket closed", f"**Closed by:** {interaction.user.mention}\n**Channel:** {channel.mention}", COLOR_DANGER))

        await channel.delete(reason=f"Ticket closed by {interaction.user} ({interaction.user.id})")

@bot.tree.command(name="tickets", description="Send the ticket panel.")
@discord.app_commands.describe(channel="Optional channel to send the panel into")
async def tickets_cmd(interaction: discord.Interaction, channel: Optional[discord.TextChannel] = None):
    if interaction.guild is None:
        return await safe_reply(interaction, "הפקודה עובדת רק בשרת.", ephemeral=True)

    if not isinstance(interaction.user, discord.Member):
        return await safe_reply(interaction, "לא ניתן לזהות את המשתמש.", ephemeral=True)

    cfg = get_guild_config(interaction.guild)
    if not is_staff_member(interaction.user, cfg.support_role_name):
        return await safe_reply(interaction, "רק צוות יכול לשלוח פאנל טיקטים.", ephemeral=True)

    target = channel or interaction.channel
    if not isinstance(target, discord.TextChannel):
        return await safe_reply(interaction, "ערוץ לא תקין.", ephemeral=True)

    await target.send(embed=build_panel_embed(), view=TicketPanelView())
    await safe_reply(interaction, f"פאנל נשלח ל-{target.mention}.", ephemeral=True)

@bot.tree.command(name="panel", description="Alias for /tickets")
@discord.app_commands.describe(channel="Optional channel to send the panel into")
async def panel_cmd(interaction: discord.Interaction, channel: Optional[discord.TextChannel] = None):
    await tickets_cmd(interaction, channel)

@bot.tree.command(name="setup", description="Configure ticket bot settings.")
@discord.app_commands.describe(
    ticket_category_name="Ticket category name",
    log_channel_name="Log channel name",
    support_role_name="Support role name",
    transcripts_channel_name="Transcripts channel name",
)
async def setup_cmd(
    interaction: discord.Interaction,
    ticket_category_name: Optional[str] = None,
    log_channel_name: Optional[str] = None,
    support_role_name: Optional[str] = None,
    transcripts_channel_name: Optional[str] = None,
):
    if interaction.guild is None:
        return await safe_reply(interaction, "הפקודה עובדת רק בשרת.", ephemeral=True)

    if not isinstance(interaction.user, discord.Member) or not interaction.user.guild_permissions.administrator:
        return await safe_reply(interaction, "רק אדמין יכול להשתמש בפקודה זו.", ephemeral=True)

    cfg = get_guild_config(interaction.guild)
    if ticket_category_name:
        cfg.ticket_category_name = ticket_category_name
    if log_channel_name:
        cfg.log_channel_name = log_channel_name
    if support_role_name:
        cfg.support_role_name = support_role_name
    if transcripts_channel_name:
        cfg.transcripts_channel_name = transcripts_channel_name

    embed = build_status_embed(
        "Configuration updated",
        f"**Category:** {cfg.ticket_category_name}\n**Logs:** {cfg.log_channel_name}\n**Support role:** {cfg.support_role_name}\n**Transcripts:** {cfg.transcripts_channel_name}",
        COLOR_INFO,
    )
    await interaction.response.send_message(embed=embed, ephemeral=True)

@bot.tree.command(name="config", description="Show current configuration.")
async def config_cmd(interaction: discord.Interaction):
    if interaction.guild is None:
        return await safe_reply(interaction, "הפקודה עובדת רק בשרת.", ephemeral=True)

    cfg = get_guild_config(interaction.guild)
    embed = discord.Embed(title="Ticket Bot Config", color=COLOR_NEUTRAL)
    embed.add_field(name="Category", value=cfg.ticket_category_name, inline=False)
    embed.add_field(name="Log Channel", value=cfg.log_channel_name, inline=False)
    embed.add_field(name="Support Role", value=cfg.support_role_name, inline=False)
    embed.add_field(name="Transcripts Channel", value=cfg.transcripts_channel_name, inline=False)
    await interaction.response.send_message(embed=embed, ephemeral=True)

@bot.tree.command(name="ping", description="Check bot latency.")
async def ping_cmd(interaction: discord.Interaction):
    await interaction.response.send_message(f"Pong! `{round(bot.latency * 1000)}ms`", ephemeral=True)

@bot.tree.command(name="close", description="Close the current ticket.")
async def close_cmd(interaction: discord.Interaction):
    view = TicketControlView()
    await view.close.callback(interaction, view.children[3])  # type: ignore

@bot.tree.command(name="claim", description="Claim the current ticket.")
async def claim_cmd(interaction: discord.Interaction):
    view = TicketControlView()
    await view.claim.callback(interaction, view.children[0])  # type: ignore

@bot.tree.command(name="reopen", description="Reopen the current ticket.")
async def reopen_cmd(interaction: discord.Interaction):
    view = TicketControlView()
    await view.reopen.callback(interaction, view.children[1])  # type: ignore

@bot.tree.command(name="transcript", description="Generate a transcript for the current ticket.")
async def transcript_cmd(interaction: discord.Interaction):
    view = TicketControlView()
    await view.transcript.callback(interaction, view.children[2])  # type: ignore

@bot.command()
@commands.has_permissions(administrator=True)
async def sendpanel(ctx: commands.Context):
    await ctx.send(embed=build_panel_embed(), view=TicketPanelView())

@bot.command()
@commands.has_permissions(administrator=True)
async def setsupport(ctx: commands.Context, *, role_name: str):
    cfg = get_guild_config(ctx.guild)
    cfg.support_role_name = role_name
    await ctx.reply(f"Support role set to `{role_name}`", mention_author=False)

@bot.command()
@commands.has_permissions(administrator=True)
async def setlogs(ctx: commands.Context, *, channel_name: str):
    cfg = get_guild_config(ctx.guild)
    cfg.log_channel_name = channel_name
    await ctx.reply(f"Log channel set to `{channel_name}`", mention_author=False)

@bot.command()
@commands.has_permissions(administrator=True)
async def setcategory(ctx: commands.Context, *, category_name: str):
    cfg = get_guild_config(ctx.guild)
    cfg.ticket_category_name = category_name
    await ctx.reply(f"Ticket category set to `{category_name}`", mention_author=False)

@bot.command()
async def helpme(ctx: commands.Context):
    embed = discord.Embed(title="Ticket Bot Help", color=COLOR_PANEL)
    embed.add_field(name="/tickets or /panel", value="Send the ticket panel.", inline=False)
    embed.add_field(name="/setup", value="Configure category, logs, support role and transcripts channel.", inline=False)
    embed.add_field(name="/config", value="Show current config.", inline=False)
    embed.add_field(name="Ticket buttons", value="Claim / Reopen / Transcript / Close", inline=False)
    await ctx.reply(embed=embed, mention_author=False)

@bot.event
async def on_ready():
    print(f"Logged in as {bot.user} (ID: {bot.user.id})")
    try:
        synced = await bot.tree.sync()
        print(f"Synced {len(synced)} application commands.")
    except Exception as exc:
        print(f"Failed to sync commands: {exc}")

    bot.add_view(TicketPanelView())
    bot.add_view(TicketControlView())
    print("Persistent views registered. Bot is ready.")

@bot.event
async def on_guild_join(guild: discord.Guild):
    guild_configs[guild.id] = GuildConfig()
    try:
        await ensure_category(guild, DEFAULT_TICKET_CATEGORY_NAME)
        await ensure_text_channel(guild, DEFAULT_LOG_CHANNEL_NAME)
        await ensure_text_channel(guild, DEFAULT_TRANSCRIPTS_CHANNEL_NAME)
    except discord.Forbidden:
        pass

def main():
    if not TOKEN:
        print("No token found. Put it in .env as DISCORD_TOKEN=YOUR_TOKEN")
        return
    bot.run(TOKEN)

if __name__ == "__main__":
    main()
