"""What the six voice endpoints for bots could look like. A small stand-in to show the idea, not production code.

LIVEKIT_URL, LIVEKIT_API_KEY, LIVEKIT_API_SECRET: your LiveKit server.
BOTS: {"token of a bot": "its id"}, CHATS: the chats these bots are in, MAY_OPEN: {"id of a bot": [chats where it is the
organizer or a helper]}. Yours come from the database.
"""
import datetime
import json
import os

from aiohttp import web
from livekit import api

URL, KEY, SECRET = (os.environ[k] for k in ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET"))
BOTS = json.loads(os.environ["BOTS"])
CHATS = set(json.loads(os.environ["CHATS"]))
MAY_OPEN = json.loads(os.environ.get("MAY_OPEN", "{}"))
MAY_LISTEN = set(json.loads(os.environ.get("MAY_LISTEN", os.environ["CHATS"])))  # the organizer switched listening on
routes = web.RouteTableDef()


def no(status, error):
    return web.json_response({"error": error}, status=status)


def who(request):
    """The bot behind Bot-Token and the chat it may enter, or the refusal."""
    bot = BOTS.get(request.headers.get("Bot-Token", ""))
    if not bot:
        return None, None, no(401, "invalid_token")
    chat = request.match_info["chat_id"]
    if chat not in CHATS:
        return None, None, no(403, "not_in_chat")
    return "bot:" + bot, chat, None


async def people(request, chat):
    if not (await request.app["lk"].room.list_rooms(api.ListRoomsRequest(names=[chat]))).rooms:
        return []
    found = await request.app["lk"].room.list_participants(api.ListParticipantsRequest(room=chat))
    return [p.identity for p in found.participants]


def ticket(identity, chat, speak, hear):
    """Good for one room, and only to get in: LiveKit keeps a connected bot in after it runs out."""
    grants = api.VideoGrants(
        room_join=True, room=chat, can_publish=speak, can_publish_sources=["microphone"] if speak else [],
        can_subscribe=hear, can_publish_data=False,
    )
    token = api.AccessToken(KEY, SECRET).with_identity(identity).with_ttl(datetime.timedelta(minutes=2)).with_grants(grants)
    return web.json_response({"token": token.to_jwt(), "url": URL, "room": chat, "role": "speaker" if speak else "listener"})


def may_open(bot, chat):
    """Only the organizer or a helper, as in the app."""
    return chat in MAY_OPEN.get(bot.removeprefix("bot:"), [])


@routes.post("/bot/chat/{chat_id}/voice/start")
async def start(request):
    """Open a voice chat and enter it as a speaker. If one is open already, just enter."""
    bot, chat, refused = who(request)
    if refused:
        return refused
    if not may_open(bot, chat):
        return no(403, "not_organizer_or_helper")
    # Here Karbo also marks the chat as voice active and sends VOICE_CHAT_STARTED.
    return ticket(bot, chat, speak=True, hear=chat in MAY_LISTEN)


@routes.post("/bot/chat/{chat_id}/voice/join")
async def join(request):
    """Enter an open voice chat as a speaker."""
    bot, chat, refused = who(request)
    if refused:
        return refused
    if not await people(request, chat):
        return no(409, "voice_not_active")
    return ticket(bot, chat, speak=True, hear=chat in MAY_LISTEN)


@routes.post("/bot/chat/{chat_id}/voice/listen")
async def listen(request):
    """Enter an open voice chat as a listener."""
    bot, chat, refused = who(request)
    if refused:
        return refused
    if chat not in MAY_LISTEN:
        return no(403, "listening_not_allowed")
    if not await people(request, chat):
        return no(409, "voice_not_active")
    return ticket(bot, chat, speak=False, hear=True)


@routes.post("/bot/chat/{chat_id}/voice/leave")
async def leave(request):
    """Safe to call twice, and after a crash."""
    bot, chat, refused = who(request)
    if refused:
        return refused
    if bot in await people(request, chat):
        await request.app["lk"].room.remove_participant(api.RoomParticipantIdentity(room=chat, identity=bot))
    return web.json_response({"ok": True})


@routes.post("/bot/chat/{chat_id}/voice/end")
async def end(request):
    """Close the voice chat for everyone."""
    bot, chat, refused = who(request)
    if refused:
        return refused
    if not may_open(bot, chat):
        return no(403, "not_organizer_or_helper")
    if await people(request, chat):
        await request.app["lk"].room.delete_room(api.DeleteRoomRequest(room=chat))
        # Here Karbo also sends VOICE_CHAT_ENDED.
    return web.json_response({"ok": True})


@routes.get("/bot/chat/{chat_id}/voice/status")
async def status(request):
    _, chat, refused = who(request)
    if refused:
        return refused
    members = await people(request, chat)
    return web.json_response({"active": bool(members), "members": members})


async def livekit(app):
    async with api.LiveKitAPI(URL.replace("ws", "http", 1), KEY, SECRET) as app["lk"]:
        yield


app = web.Application()
app.cleanup_ctx.append(livekit)
app.add_routes(routes)
if __name__ == "__main__":
    web.run_app(app, host="127.0.0.1", port=int(os.environ.get("PORT", 8080)))
