"""Voice chats for KarboAI bots.

    player = Player(TOKEN)
    await player.play(chat_id, "song.mp3")  # goes into the voice chat by itself
    await player.pause(chat_id)
    await player.leave(chat_id)

Player is all that most bots need. KarboVoice below it is for bots that listen, or want to know who comes and goes.

Needs ffmpeg, and: pip install aiohttp livekit numpy
"""
import asyncio
import json
import os
from collections import defaultdict
from urllib.parse import quote

import aiohttp
import numpy as np
from livekit import rtc
from livekit.rtc.participant import PublishTrackError

RATE = 48_000
FRAME = RATE // 50  # 20 ms, mono


class VoiceError(Exception):
    """Everything that can go wrong here. Catch this one, or one of the kinds below.

    If Karbo refused, `status` is the HTTP status and `code` is its word for the reason.
    """

    def __init__(self, text="", status=None, code=None):
        super().__init__(text or (self.__doc__ or "").strip())
        self.status, self.code = status, code


class BadToken(VoiceError):
    """The bot token is wrong."""


class NotInChat(VoiceError):
    """The bot is not in this chat."""


class NotHelper(VoiceError):
    """Only the organizer or a helper may open or close a voice chat."""


class InviteOnly(VoiceError):
    """This voice chat is by invitation, and the bot has none."""


class WrongChatType(VoiceError):
    """Bots can use voice chats only in public and private group chats."""


class Banned(VoiceError):
    """The bot is banned."""


class Unavailable(VoiceError):
    """Voice chats are not working at the moment."""


class ListeningOff(VoiceError):
    """This chat does not allow bots to listen."""


class NoVoiceChat(VoiceError):
    """There is no open voice chat."""


class BusyElsewhere(VoiceError):
    """The bot is already in as many voice chats as it may be at once."""


class RateLimited(VoiceError):
    """Too many requests. `retry_after` says how many seconds to wait, if Karbo did."""

    retry_after = None


class ConnectionFailed(VoiceError):
    """Karbo or the voice server could not be reached."""


class NotConnected(VoiceError):
    """The bot is not in the voice chat."""


class ListenerOnly(VoiceError):
    """The bot entered as a listener, so it has no microphone."""


class BadFile(VoiceError):
    """The file is missing, or it has no sound that ffmpeg can read."""


class NoFfmpeg(VoiceError):
    """ffmpeg is not installed."""


REFUSALS = {
    "invalid_token": BadToken,
    "not_in_chat": NotInChat,
    "not_organizer_or_helper": NotHelper,
    "listening_not_allowed": ListeningOff,
    "voice_not_active": NoVoiceChat,
    "voice_invite_only": InviteOnly,
    "chat_type_not_allowed": WrongChatType,
    "bot_banned": Banned,
    "voice_unavailable": Unavailable,
    "already_in_realtime": BusyElsewhere,
}


def refusal(status, body, retry_after=None):
    """The error for an answer of Karbo that is not a yes."""
    try:
        code = json.loads(body)["error"]
    except (ValueError, KeyError, TypeError):
        code = None
    code = code if isinstance(code, str) else None
    kind = REFUSALS.get(code) or {401: BadToken, 429: RateLimited}.get(status, VoiceError)
    error = kind("" if kind is not VoiceError else f"Karbo answered {status}: {body[:300]}", status, code)
    if kind is RateLimited and (retry_after or "").isdecimal():
        error.retry_after = int(retry_after)
    return error


class Player:
    """Sound in voice chats, with nothing to keep: every call only takes the chat id. One per bot is enough.

    play() and start() go into the voice chat if the bot is not in it, and open one if there is none. To open one, the
    bot has to be the organizer or a helper. The others raise NotConnected if the bot is not in.
    """

    def __init__(self, token, base_url="https://api.karboai.com"):
        self._api, self._voices, self._locks = KarboVoice(token, base_url), {}, defaultdict(asyncio.Lock)

    async def start(self, chat_id):
        """Be in the voice chat. Returns its Voice, always the same one while the bot is in."""
        async with self._locks[chat_id]:
            voice = self._voices.get(chat_id)
            if voice is None or not voice.connected:
                try:
                    voice = await self._api.join(chat_id)
                except NoVoiceChat:
                    voice = await self._api.start(chat_id)
                self._voices[chat_id] = voice
            return voice

    async def play(self, chat_id, file):
        """Play an audio file from this computer, in place of what is playing. Returns when it starts."""
        await (await self.start(chat_id)).play(file)

    async def wait(self, chat_id):
        """Wait for the end. True: it played to the end. False: stopped, or nothing was playing."""
        return await self._voice(chat_id).wait()

    async def pause(self, chat_id):
        self._voice(chat_id).pause()

    async def resume(self, chat_id):
        self._voice(chat_id).resume()

    async def stop(self, chat_id):
        await self._voice(chat_id).stop()

    async def volume(self, chat_id, percent):
        """0 to 100."""
        self._voice(chat_id).set_volume(percent)

    async def mute(self, chat_id):
        self._voice(chat_id).mute()

    async def unmute(self, chat_id):
        self._voice(chat_id).unmute()

    async def members(self, chat_id):
        """The ids of everyone else in the voice chat."""
        return self._voice(chat_id).members

    async def leave(self, chat_id):
        """Leave the voice chat. Does nothing if the bot is not in."""
        async with self._locks[chat_id]:
            voice = self._voices.pop(chat_id, None)
            if voice:
                await voice.leave()

    async def end(self, chat_id):
        """Close the voice chat for everyone. The bot has to be the organizer or a helper."""
        async with self._locks[chat_id]:
            await self._api._call("POST", chat_id, "end")
            voice = self._voices.pop(chat_id, None)
            if voice:
                await voice.leave()

    def _voice(self, chat_id):
        voice = self._voices.get(chat_id)
        if voice is None or not voice.connected:
            raise NotConnected()
        return voice


class KarboVoice:
    """The voice endpoints. One per bot is enough."""

    def __init__(self, token, base_url="https://api.karboai.com"):
        self._token, self._base = token, base_url.rstrip("/")

    async def _call(self, method, chat_id, action):
        url = f"{self._base}/bot/chat/{quote(chat_id, safe='')}/voice/{action}"
        limit = aiohttp.ClientTimeout(total=20)
        try:
            async with aiohttp.ClientSession(headers={"Bot-Token": self._token}, timeout=limit) as http:
                async with http.request(method, url) as answer:
                    if answer.status >= 300:
                        raise refusal(answer.status, await answer.text(), answer.headers.get("Retry-After"))
                    return await answer.json()
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as error:
            raise ConnectionFailed(f"Karbo could not be reached: {error!r}") from error

    async def status(self, chat_id):
        """{"active": bool, "members": [user ids]}"""
        return await self._call("GET", chat_id, "status")

    async def start(self, chat_id, **events):
        """Open a voice chat in `chat_id` and enter it. The bot has to be the organizer or a helper there.

        Takes the same on_... functions as join(). If a voice chat is open already, the bot just enters.
        """
        return await self._enter(chat_id, "start", **events)

    async def join(self, chat_id, *, listen_only=False, **events):
        """Enter the open voice chat of `chat_id`.

        on_audio(user_id, pcm): 16-bit mono sound at 48 kHz. Without it the bot receives nobody's sound.
        on_join(user_id), on_leave(user_id): someone came or went.
        on_close(reason): the bot is out, and not because it called leave().
        All four are plain functions and must return quickly.
        """
        return await self._enter(chat_id, "listen" if listen_only else "join", **events)

    async def _enter(self, chat_id, action, on_audio=None, on_join=None, on_leave=None, on_close=None):
        ticket = await self._call("POST", chat_id, action)
        voice = Voice(self, chat_id, on_audio, on_join, on_leave, on_close)
        try:
            await voice._enter(ticket, action == "listen")
        except BaseException as error:
            try:
                await voice.leave()
            except VoiceError:
                pass  # what went wrong first is the news
            if isinstance(error, (rtc.ConnectError, PublishTrackError, asyncio.TimeoutError)):
                raise ConnectionFailed(f"could not enter the voice chat: {error!r}") from error
            raise
        return voice


class Voice:
    """A voice chat the bot is in. Made by KarboVoice.start() or join()."""

    def __init__(self, api, chat_id, on_audio, on_join, on_leave, on_close):
        self.chat_id = chat_id
        self._api, self._on_audio = api, on_audio
        self._room, self._source, self._track = rtc.Room(), None, None
        self._playing, self._ears = None, {}
        self._volume, self._stopping, self._left = 1.0, False, False
        self._go = asyncio.Event()
        self._go.set()
        self._room.on("track_subscribed", self._hear)
        self._room.on("track_unsubscribed", lambda track, *_: self._deafen(track.sid))
        if on_join:
            self._room.on("participant_connected", lambda p: on_join(p.identity))
        if on_leave:
            self._room.on("participant_disconnected", lambda p: on_leave(p.identity))

        def closed(reason):
            self._halt()
            if on_close and not self._left:
                on_close(rtc.DisconnectReason.Name(reason))

        self._room.on("disconnected", closed)

    async def _enter(self, ticket, listen_only):
        options = rtc.RoomOptions(auto_subscribe=self._on_audio is not None)
        await asyncio.wait_for(self._room.connect(ticket["url"], ticket["voice_token"], options), 20)
        if listen_only:
            return
        # A short queue, so that pause and stop are heard at once.
        self._source = rtc.AudioSource(RATE, 1, queue_size_ms=200)
        self._track = rtc.LocalAudioTrack.create_audio_track("bot", self._source)
        options = rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE, dtx=False)
        await asyncio.wait_for(self._room.local_participant.publish_track(self._track, options), 15)

    @property
    def connected(self):
        return self._room.isconnected()

    @property
    def members(self):
        """The ids of everyone else in the voice chat."""
        return list(self._room.remote_participants)

    # Speaking

    async def play(self, file):
        """Play an audio file from this computer, in place of what is playing. Returns when it starts."""
        if self._source is None:
            raise ListenerOnly()
        await self.stop()
        if not self.connected:
            raise NotConnected()
        if not os.path.isfile(file):
            raise BadFile()
        try:
            decoder = await asyncio.create_subprocess_exec(
                "ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe", "-i", f"file:{file}", "-vn",
                "-ac", "1", "-ar", str(RATE), "-f", "s16le", "pipe:1",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            )
        except OSError as error:
            raise NoFfmpeg() from error
        self._stopping = False
        self._go.set()
        self._playing = asyncio.create_task(self._feed(decoder))

    async def wait(self):
        """Wait for the end. True: it played to the end. False: stopped, or nothing was playing."""
        return await asyncio.shield(self._playing) if self._playing else False

    def pause(self):
        self._go.clear()

    def resume(self):
        self._go.set()

    async def stop(self):
        task, self._playing = self._playing, None
        if task:
            self._halt()
            await asyncio.wait([task])
            if not task.cancelled():
                task.exception()  # play() and leave() do not care why the last file ended

    def set_volume(self, percent):
        """0 to 100."""
        self._volume = max(0, min(100, percent)) / 100

    def mute(self):
        """Close the microphone. Everyone sees the bot as muted, and the file goes on in silence."""
        if self._track:
            self._track.mute()

    def unmute(self):
        if self._track:
            self._track.unmute()

    def _halt(self):
        self._stopping = True
        self._go.set()

    async def _feed(self, decoder):
        gain, any_sound = 0.0, False
        try:
            while not self._stopping:
                try:
                    data = await decoder.stdout.readexactly(FRAME * 2)
                except asyncio.IncompleteReadError as end:
                    data = end.partial[: len(end.partial) // 2 * 2]
                if not data:
                    if not any_sound:
                        raise BadFile()
                    await self._source.wait_for_playout()
                    return not self._stopping
                any_sound = True
                # Glide to the new loudness within the frame: a jump is heard as a click.
                want = self._volume if self._go.is_set() else 0.0
                pcm = np.frombuffer(data, "<i2") * np.linspace(gain, want, len(data) // 2)
                gain = want
                await self._source.capture_frame(rtc.AudioFrame(pcm.astype("<i2").tobytes(), RATE, 1, len(pcm)))
                await self._go.wait()
            return False
        finally:
            if decoder.returncode is None:
                decoder.kill()
            await decoder.wait()

    # Listening

    def _hear(self, track, _publication, person):
        if self._on_audio and track.kind == rtc.TrackKind.KIND_AUDIO:
            self._ears[track.sid] = asyncio.create_task(self._listen(track, person.identity))

    async def _listen(self, track, user_id):
        # Keeps the last second at most, if on_audio is slow.
        stream = rtc.AudioStream(track, capacity=100, sample_rate=RATE, num_channels=1)
        try:
            async for event in stream:
                self._on_audio(user_id, bytes(event.frame.data))
        finally:
            await stream.aclose()

    def _deafen(self, sid):
        task = self._ears.pop(sid, None)
        if task:
            task.cancel()

    async def end(self):
        """Close the voice chat for everyone. The bot has to be the organizer or a helper."""
        await self._api._call("POST", self.chat_id, "end")
        await self.leave()

    async def leave(self):
        """Leave the voice chat. Safe to call twice."""
        if self._left:
            return
        self._left = True
        await self.stop()
        for sid in list(self._ears):
            self._deafen(sid)
        try:
            await self._room.disconnect()
        finally:
            await self._api._call("POST", self.chat_id, "leave")
