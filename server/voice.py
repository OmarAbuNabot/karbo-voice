"""Voice chats for bots, Karbo's side: who may enter, and the LiveKit ticket.

No web framework in here. A route passes three things to `VoiceChats.handle` and sends back what it returns:

    status, headers, body = await voice.handle("start", request.headers.get("Bot-Token"), chat_id)

What this file has to know about bots and chats it asks a `Karbo`: five functions for you to fill in.
"""
import asyncio
import contextlib
import datetime
import logging
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlsplit

import aiohttp
from livekit import api
from livekit.protocol.models import ParticipantPermission, TrackSource

log = logging.getLogger("karbo.voice")  # who did what in which chat; never a token

ACTIONS = {"start": "POST", "join": "POST", "listen": "POST", "leave": "POST", "end": "POST", "status": "GET"}
GROUP_CHATS = (0, 3)  # public and private; a bot has no voice chat in a DM


@dataclass(frozen=True)
class Bot:
    id: str
    name: str = ""
    banned: bool = False


@dataclass(frozen=True)
class Chat:
    type: int  # chat_type as in the events: 0 public, 1 bot-DM, 2 PM, 3 private
    organizer_id: str
    helper_ids: frozenset = frozenset()
    invite_only: bool = False  # voice_invite_only
    invited_ids: frozenset = frozenset()  # who was invited to speak, while it is invite-only
    bots_may_listen: bool = False  # new: off until the organizer switches it on


class Karbo(Protocol):
    """The five things to connect to your own code."""

    async def bot(self, token: str) -> Bot | None:
        """The bot of a Bot-Token, or None."""

    async def chat(self, chat_id: str, bot_id: str) -> Chat | None:
        """The chat, or None if it does not exist, or the bot is not in it or is banned."""

    async def voice_chats_of(self, bot_id: str) -> set[str]:
        """The chats whose voice chats this bot is in now. LiveKit's joined and left webhooks tell you."""

    async def started(self, chat_id: str, bot_id: str) -> None:
        """A bot opened a voice chat: do what you do when a person opens one (is_voice_active, message type 7)."""

    async def ended(self, chat_id: str, bot_id: str) -> None:
        """A bot closed a voice chat for everyone (message type 8)."""


@contextlib.contextmanager
def gone_is_fine():
    """Someone can leave between our look and our word to LiveKit."""
    try:
        yield
    except api.TwirpError as error:
        if error.code != "not_found":
            raise


class Refusal(Exception):
    def __init__(self, status, code, headers=None):
        super().__init__(code)
        self.status, self.code, self.headers = status, code, headers or {}


class VoiceChats:
    def __init__(self, karbo: Karbo, url, api_key, api_secret, *, ticket_seconds=30, entries_per_minute=20, chats_at_once=4):
        """`url` is the LiveKit address that bots connect to.

        A bot can be in `chats_at_once` voice chats at the same time: one LiveKit room and one ticket for each.
        """
        address = urlsplit(url)
        if address.scheme != "wss" and address.hostname not in ("localhost", "127.0.0.1"):
            raise ValueError("LiveKit has to be reached through wss://, or tickets travel in the open")
        if len(api_secret) < 32:
            raise ValueError("the LiveKit API secret is too short, use at least 32 characters")
        self._karbo, self._url, self._key, self._secret = karbo, url, api_key, api_secret
        self._ticket_seconds, self._limit = ticket_seconds, entries_per_minute
        self._chats_at_once = chats_at_once
        self._entries = defaultdict(deque)
        self._livekit = None
        self._webhooks = api.WebhookReceiver(api.TokenVerifier(api_key, api_secret))

    async def __aenter__(self):
        timeout = aiohttp.ClientTimeout(total=10)
        self._livekit = api.LiveKitAPI(self._url.replace("ws", "http", 1), self._key, self._secret, timeout=timeout)
        return self

    async def __aexit__(self, *_):
        await self._livekit.aclose()

    async def handle(self, action, bot_token, chat_id):
        """Answer one request: (HTTP status, headers, JSON body)."""
        headers, bot = {"Cache-Control": "no-store"}, None
        try:
            if action not in ACTIONS:
                raise Refusal(404, "not_found")
            bot = await self._karbo.bot(bot_token) if bot_token else None
            if bot is None:
                raise Refusal(401, "invalid_token")
            if bot.banned:
                raise Refusal(403, "bot_banned")
            chat = await self._karbo.chat(chat_id, bot.id)
            if chat is None:
                raise Refusal(403, "not_in_chat")
            if chat.type not in GROUP_CHATS:
                raise Refusal(403, "chat_type_not_allowed")
            status, body = 200, await getattr(self, "_" + action)(bot, chat_id, chat)
        except Refusal as no:
            status, body = no.status, {"error": no.code}
            headers.update(no.headers)
        except (api.TwirpError, aiohttp.ClientError, asyncio.TimeoutError) as error:
            log.error("LiveKit did not answer: %s", type(error).__name__)
            status, body = 503, {"error": "voice_unavailable"}
        log.info("%s bot=%s chat=%r: %s", action, bot.id if bot else None, chat_id, body.get("error", "ok"))
        return status, headers, body

    # The six requests

    async def _start(self, bot, chat_id, chat):
        self._need_helper(bot, chat)
        await self._may_enter(bot, chat_id)
        new = not await self._people(chat_id)
        ticket = self._ticket(bot, chat_id, speak=True, hear=chat.bots_may_listen)
        if new:
            await self._karbo.started(chat_id, bot.id)
        return ticket

    async def _join(self, bot, chat_id, chat):
        if chat.invite_only and not self._is_helper(bot, chat) and bot.id not in chat.invited_ids:
            raise Refusal(403, "voice_invite_only")
        await self._may_enter(bot, chat_id)
        await self._need_active(chat_id)
        return self._ticket(bot, chat_id, speak=True, hear=chat.bots_may_listen)

    async def _listen(self, bot, chat_id, chat):
        if not chat.bots_may_listen:
            raise Refusal(403, "listening_not_allowed")
        await self._may_enter(bot, chat_id)
        await self._need_active(chat_id)
        return self._ticket(bot, chat_id, speak=False, hear=True)

    async def _leave(self, bot, chat_id, chat):
        await self.remove(chat_id, bot.id)
        return {"ok": True}

    async def _end(self, bot, chat_id, chat):
        self._need_helper(bot, chat)
        if await self._people(chat_id):
            with gone_is_fine():
                await self._livekit.room.delete_room(api.DeleteRoomRequest(room=chat_id))
            await self._karbo.ended(chat_id, bot.id)
        return {"ok": True}

    async def _status(self, bot, chat_id, chat):
        members = [person.identity for person in await self._people(chat_id)]
        return {"active": bool(members), "members": members}

    # LiveKit looks at a ticket only on the way in, and up to a minute after its end. These close that gap

    async def webhook(self, body, authorization):
        """Give every LiveKit webhook to this: the raw body as text and its Authorization header.

        Looks again at each bot that comes in, so an old ticket is worth nothing once its bot was kicked.
        False means that the webhook is not from your LiveKit server: answer 401.
        """
        try:
            event = self._webhooks.receive(body, authorization or "")
        except Exception:  # whatever is wrong with it, it is not a signed webhook
            log.warning("a LiveKit webhook without a good signature")
            return False
        person, chat_id = event.participant, event.room.name
        if event.event == "participant_joined" and person.attributes.get("karbo.bot") == "1":
            chat = await self._karbo.chat(chat_id, person.identity)
            if chat is None:
                log.warning("bot=%s came into chat=%r with an old ticket", person.identity, chat_id)
                await self.remove(chat_id, person.identity)
            elif not chat.bots_may_listen:
                await self.listening_changed(chat_id, False)
        return True

    async def remove(self, chat_id, bot_id):
        """Take a bot out: it was kicked from the chat, banned, or its token was changed."""
        if any(person.identity == bot_id for person in await self._people(chat_id)):
            with gone_is_fine():
                await self._livekit.room.remove_participant(api.RoomParticipantIdentity(room=chat_id, identity=bot_id))

    async def listening_changed(self, chat_id, allowed):
        """The organizer switched listening for bots on or off: do it for the bots already inside."""
        for person in await self._people(chat_id):
            if person.attributes.get("karbo.bot") != "1":
                continue
            if not person.permission.can_publish and not allowed:
                await self.remove(chat_id, person.identity)
            elif person.permission.can_publish:
                permission = ParticipantPermission(
                    can_publish=True, can_publish_sources=[TrackSource.MICROPHONE], can_subscribe=allowed
                )
                change = api.UpdateParticipantRequest(room=chat_id, identity=person.identity, permission=permission)
                with gone_is_fine():
                    await self._livekit.room.update_participant(change)

    # The rules

    @staticmethod
    def _is_helper(bot, chat):
        return bot.id == chat.organizer_id or bot.id in chat.helper_ids

    def _need_helper(self, bot, chat):
        if not self._is_helper(bot, chat):
            raise Refusal(403, "not_organizer_or_helper")

    async def _need_active(self, chat_id):
        if not await self._people(chat_id):
            raise Refusal(409, "voice_not_active")

    async def _may_enter(self, bot, chat_id):
        # Counted in this process. With several servers, count in the place where your other limits live.
        now, entries = time.monotonic(), self._entries[bot.id]
        while entries and now - entries[0] >= 60:
            entries.popleft()
        if len(entries) >= self._limit:
            raise Refusal(429, "rate_limit_exceeded", {"Retry-After": str(int(60 - (now - entries[0])) + 1)})
        entries.append(now)
        if len(await self._karbo.voice_chats_of(bot.id) - {chat_id}) >= self._chats_at_once:
            raise Refusal(409, "already_in_realtime")

    async def _people(self, chat_id):
        rooms = await self._livekit.room.list_rooms(api.ListRoomsRequest(names=[chat_id]))
        if not rooms.rooms:
            return []
        with gone_is_fine():
            found = await self._livekit.room.list_participants(api.ListParticipantsRequest(room=chat_id))
            return list(found.participants)
        return []

    def _ticket(self, bot, chat_id, speak, hear):
        """A signed ticket: this bot, this room, these rights, half a minute. LiveKit keeps the bot in after that."""
        grants = api.VideoGrants(
            room_join=True,
            room=chat_id,
            can_publish=speak,
            can_publish_sources=["microphone"] if speak else [],
            can_subscribe=hear,
            can_publish_data=False,
            can_update_own_metadata=False,
        )
        token = (
            api.AccessToken(self._key, self._secret)
            .with_identity(bot.id)
            .with_name(bot.name)
            .with_attributes({"karbo.bot": "1"})
            .with_ttl(datetime.timedelta(seconds=self._ticket_seconds))
            .with_grants(grants)
        )
        role = "speaker" if speak else "listener"
        return {"url": self._url, "voice_token": token.to_jwt(), "room": chat_id, "role": role, "expires_in": self._ticket_seconds}
