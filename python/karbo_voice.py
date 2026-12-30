"""Voice chats for KarboAI bots: start, join, play, pause, resume, stop, volume, mute, listen, leave, end.

    voice = await KarboVoice(TOKEN).start(chat_id)
    await voice.play("song.mp3")
    await voice.wait()
    await voice.leave()

Needs ffmpeg, and: pip install aiohttp livekit numpy
"""
import asyncio
from urllib.parse import quote

import aiohttp
import numpy as np
from livekit import rtc

RATE = 48_000
FRAME = RATE // 50  # 20 ms, mono


class VoiceError(Exception):
    """Karbo or the voice server said no. `status` is the HTTP status, if there was one."""

    def __init__(self, text, status=None):
        super().__init__(text)
        self.status = status


class KarboVoice:
    """The voice endpoints. One per bot is enough."""

    def __init__(self, token, base_url="https://api.karboai.com"):
        self._token, self._base = token, base_url.rstrip("/")

    async def _call(self, method, chat_id, action):
        url = f"{self._base}/bot/chat/{quote(chat_id, safe='')}/voice/{action}"
        limit = aiohttp.ClientTimeout(total=20)
        async with aiohttp.ClientSession(headers={"Bot-Token": self._token}, timeout=limit) as http:
            async with http.request(method, url) as answer:
                if answer.status >= 300:
                    raise VoiceError((await answer.text())[:300], answer.status)
                return await answer.json()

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
            await voice.leave()
            if isinstance(error, (rtc.ConnectError, asyncio.TimeoutError)):
                raise VoiceError(f"could not enter the voice chat: {error}") from error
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
        await asyncio.wait_for(self._room.connect(ticket["url"], ticket["token"], options), 20)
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
            raise VoiceError("the bot is here as a listener")
        await self.stop()
        if not self.connected:
            raise VoiceError("the bot is not in the voice chat")
        decoder = await asyncio.create_subprocess_exec(
            "ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe", "-i", f"file:{file}", "-vn", "-ac", "1",
            "-ar", str(RATE), "-f", "s16le", "pipe:1",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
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
                        raise VoiceError("ffmpeg could not read the file")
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
