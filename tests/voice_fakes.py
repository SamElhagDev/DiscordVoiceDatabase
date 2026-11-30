"""Fakes shared by the VoiceDatabase cog tests: context, guild, interaction, voice client."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

GUILD = 111
INVOKER = 222
TARGET = 333
# 2026-01-15 12:00 Eastern — far from a DST change, so day maths is stable.
T0 = 1_768_496_400.0


def run(coro):
    return asyncio.run(coro)


def named(mock, name):
    """MagicMock(name=...) names the mock itself; this sets the .name attribute."""
    mock.name = name
    return mock


def make_channel(name="general", members=(), channel_id=500):
    ch = named(MagicMock(), name)
    ch.id = channel_id
    ch.members = list(members)
    ch.connect = AsyncMock()
    return ch


def member(uid, bot=False, voice_channel=None):
    m = MagicMock()
    m.id = uid
    m.bot = bot
    m.mention = f"<@{uid}>"
    m.display_name = f"user{uid}"
    m.roles = []
    m.voice = SimpleNamespace(channel=voice_channel) if voice_channel else None
    return m


def make_guild(voice_client=None, members=None):
    g = named(MagicMock(), "Guild")
    g.id = GUILD
    g.voice_client = voice_client
    lookup = members or {}
    g.get_member = lambda uid: lookup.get(uid)
    g.get_channel = MagicMock(return_value=None)
    g.voice_channels = []
    return g


def make_ctx(guild=None, author=None):
    ctx = MagicMock()
    progress = MagicMock()
    progress.edit = AsyncMock()
    ctx.send = AsyncMock(return_value=progress)
    ctx.defer = AsyncMock()
    ctx.guild = guild if guild is not None else make_guild()
    ctx.author = author or member(INVOKER)
    ctx.command = None
    return ctx


def sent_embed(sender):
    """The embed from the most recent send/followup/edit call."""
    return sender.await_args.kwargs["embed"]


def make_interaction(user_id=INVOKER, guild=None, values=None, done=False):
    i = MagicMock()
    i.user.id = user_id
    i.guild = guild if guild is not None else make_guild()
    i.response.send_message = AsyncMock()
    i.response.defer = AsyncMock()
    i.response.edit_message = AsyncMock()
    i.response.send_modal = AsyncMock()
    i.response.is_done = MagicMock(return_value=done)
    i.followup.send = AsyncMock()
    i.data = {"values": [str(v) for v in (values or [])]}
    return i


def target_user(uid=TARGET):
    return SimpleNamespace(id=uid, mention=f"<@{uid}>", display_name="Bob")


def seg(seg_id, start=T0, end=T0 + 90, path="/rec/x.ogg", transcript=None):
    return (seg_id, GUILD, 1, TARGET, start, end, path, 10, transcript)


class FakeVC:
    """A voice client whose play() finishes immediately.

    finish=False: nothing ever finishes. finish="chimes": chimes finish, the clip never does.
    """

    def __init__(self, connected=True, playing=False, channel=None, finish=True,
                 error=None, play_raises=None):
        self.connected = connected
        self.playing = playing
        self.channel = channel
        self.finish = finish
        self.error = error
        self.play_raises = play_raises
        self.played = []
        self.stops = 0
        self.move_to = AsyncMock()
        self.disconnect = AsyncMock()

    def is_connected(self):
        return self.connected

    def is_playing(self):
        return self.playing

    def stop(self):
        self.stops += 1
        self.playing = False

    def play(self, source, after=None):
        if self.play_raises:
            raise self.play_raises
        self.played.append(source)
        is_chime = getattr(source, "kind", None) == "chime"
        if self.finish is True or (self.finish == "chimes" and is_chime):
            after(self.error)
        else:
            self.playing = True


def fake_recorder(channel=None, stale=0.0):
    r = MagicMock()
    r.channel = channel or make_channel()
    r.seconds_since_last_packet = stale
    r.start = AsyncMock()
    r.stop = AsyncMock()
    r.refresh_consent = AsyncMock()
    r.user_streams = {}
    r.consented_users = set()
    return r
