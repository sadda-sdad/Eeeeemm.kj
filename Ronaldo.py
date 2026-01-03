import discord
from discord.ext import commands
import yt_dlp
import asyncio
import os

# ----------------- CONFIG -----------------
intents = discord.Intents.default()
intents.message_content = True
intents.voice_states = True
bot = commands.Bot(command_prefix="R!", intents=intents)

YDL_OPTS = {
    "format": "bestaudio/best",
    "quiet": True,
    "default_search": "auto",
    "noplaylist": True,
}

FFMPEG_OPTS = {
    "before_options": "-nostdin -reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5",
    "options": "-vn"
}

# ----------------- STATE -----------------
queue = {}
volume = {}
loop_mode = {}

panel_message = {}
now_playing = {}
song_duration = {}
song_start = {}
paused_at = {}
time_task = {}
panel_owner = {}

# ----------------- UTILS -----------------
def fmt(sec):
    m = sec // 60
    s = sec % 60
    return f"{m:02}:{s:02}"

# ----------------- YTDLP -----------------
class YTDLSource(discord.PCMVolumeTransformer):
    def __init__(self, source, *, data, vol):
        super().__init__(source, volume=vol)
        self.title = data.get("title", "Unknown")
        self.duration = int(data.get("duration", 0))

    @classmethod
    async def from_url(cls, url, loop, vol):
        loop = loop or asyncio.get_event_loop()
        with yt_dlp.YoutubeDL(YDL_OPTS) as ydl:
            data = await loop.run_in_executor(None, lambda: ydl.extract_info(url, download=False))
            if "entries" in data:
                data = data["entries"][0]
            return cls(
                discord.FFmpegPCMAudio(data["url"], **FFMPEG_OPTS),
                data=data,
                vol=vol
            )

# ----------------- TIME UPDATE -----------------
async def time_updater(gid):
    try:
        while True:
            await asyncio.sleep(1)

            if gid not in song_start or gid not in panel_message:
                break

            elapsed = int(asyncio.get_running_loop().time() - song_start[gid])
            total = song_duration.get(gid, 0)
            if elapsed > total:
                elapsed = total

            embed = discord.Embed(
                title="🎵 กำลังเล่น",
                description=(
                    f"**{now_playing.get(gid, 'Unknown')}**\n"
                    f"⏱ {fmt(elapsed)} / {fmt(total)}"
                ),
                color=0x3498db
            )
            await panel_message[gid].edit(embed=embed)
    except asyncio.CancelledError:
        pass

# ----------------- PLAY NEXT -----------------
async def play_next(ctx):
    vc = ctx.guild.voice_client
    gid = ctx.guild.id
    if not vc:
        return

    if queue.get(gid):
        url = queue[gid].pop(0)
        player = await YTDLSource.from_url(url, bot.loop, volume.get(gid, 0.5))

        now_playing[gid] = player.title
        song_duration[gid] = player.duration
        song_start[gid] = asyncio.get_running_loop().time()

        if gid in time_task:
            time_task[gid].cancel()
        time_task[gid] = asyncio.create_task(time_updater(gid))

        vc.play(
            player,
            after=lambda e: asyncio.run_coroutine_threadsafe(play_next(ctx), bot.loop)
        )
    else:
        await vc.disconnect()

# ----------------- MODALS -----------------
class AddSongModal(discord.ui.Modal, title="➕ Add Song"):
    song = discord.ui.TextInput(label="ชื่อเพลงหรือ URL", required=True)

    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx

    async def on_submit(self, interaction):
        queue.setdefault(interaction.guild.id, []).append(self.song.value)

        if not interaction.guild.voice_client:
            await self.ctx.invoke(bot.get_command("join"))

        if not interaction.guild.voice_client.is_playing():
            await play_next(self.ctx)

        await interaction.response.send_message("✅ เพิ่มเพลงแล้ว", ephemeral=True)

class VolumeModal(discord.ui.Modal, title="🔊 ตั้งค่าเสียง (0-100)"):
    vol = discord.ui.TextInput(label="ระดับเสียง", placeholder="0-100", required=True)

    async def on_submit(self, interaction):
        try:
            v = int(self.vol.value)
            if not 0 <= v <= 100:
                raise ValueError
            volume[interaction.guild.id] = v / 100
            vc = interaction.guild.voice_client
            if vc and vc.source:
                vc.source.volume = volume[interaction.guild.id]
            await interaction.response.send_message(f"🔊 ตั้งเสียงเป็น {v}%", ephemeral=True)
        except:
            await interaction.response.send_message("❌ ใส่ตัวเลข 0-100 เท่านั้น", ephemeral=True)

# ----------------- PANEL -----------------
class MusicPanel(discord.ui.View):
    def __init__(self, ctx):
        super().__init__(timeout=None)
        self.ctx = ctx

    async def interaction_check(self, interaction):
        return interaction.user.id == panel_owner.get(interaction.guild.id)

    @discord.ui.button(label="➕ ADD SONG", style=discord.ButtonStyle.secondary)
    async def add(self, interaction, _):
        await interaction.response.send_modal(AddSongModal(self.ctx))

    @discord.ui.button(label="⏯ Pause/Resume", style=discord.ButtonStyle.primary)
    async def pause(self, interaction, _):
        vc = interaction.guild.voice_client
        if vc.is_playing():
            paused_at[interaction.guild.id] = asyncio.get_running_loop().time()
            vc.pause()
        else:
            p = paused_at.pop(interaction.guild.id, None)
            if p:
                song_start[interaction.guild.id] += asyncio.get_running_loop().time() - p
            vc.resume()
        await interaction.response.defer()

    @discord.ui.button(label="⏭ Skip", style=discord.ButtonStyle.danger)
    async def skip(self, interaction, _):
        interaction.guild.voice_client.stop()
        await interaction.response.defer()

    @discord.ui.button(label="⏹ Stop", style=discord.ButtonStyle.danger)
    async def stop(self, interaction, _):
        vc = interaction.guild.voice_client
        if vc:
            await vc.disconnect()
        await interaction.response.defer()

    @discord.ui.button(label="🔊 Volume", style=discord.ButtonStyle.success)
    async def vol(self, interaction, _):
        await interaction.response.send_modal(VolumeModal())

# ----------------- COMMANDS -----------------
@bot.command()
async def join(ctx):
    if ctx.author.voice:
        await ctx.author.voice.channel.connect()
        volume[ctx.guild.id] = 0.5

@bot.command()
async def play(ctx, *, q):
    queue.setdefault(ctx.guild.id, []).append(q)
    if not ctx.voice_client:
        await ctx.invoke(bot.get_command("join"))
    if not ctx.voice_client.is_playing():
        await play_next(ctx)

@bot.command()
async def panel(ctx):
    panel_owner[ctx.guild.id] = ctx.author.id

    embed = discord.Embed(
        title="🎵 กำลังเล่น",
        description="ยังไม่มีเพลง",
        color=0x3498db
    )
    msg = await ctx.send(embed=embed, view=MusicPanel(ctx))
    panel_message[ctx.guild.id] = msg

# ----------------- RUN -----------------
bot.run(os.environ["DISCORD_TOKEN"])
