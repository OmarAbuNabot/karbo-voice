"""What the four voice endpoints for bots could look like. A small stand-in to show the idea, not production code.

LIVEKIT_URL, LIVEKIT_API_KEY, LIVEKIT_API_SECRET: your LiveKit server.
BOTS: {"token of a bot": "its id"}, CHATS: the chats these bots are in. Yours come from the database.
"""
import datetime
import json
import os

from aiohttp import web
from livekit import api

URL, KEY, SECRET = (os.environ[k] for k in ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET"))
BOTS = json.loads(os.environ["BOTS"])
CHATS = set(json.loads(os.environ["CHATS"]))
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
    found = await request.app["lk"].room.list_participants(api.ListParticipantsRequest(room=chat))
    return [p.identity for p in found.participants]


async def is_active(request, chat):
    rooms = await request.app["lk"].room.list_rooms(api.ListRoomsRequest(names=[chat]))
    return bool(rooms.rooms)


def ticket(identity, chat, speak, hear):
    """Good for one room, and only to get in: LiveKit keeps a connected bot in after it runs out."""
    grants = api.VideoGrants(
        room_join=True, room=chat, can_publish=speak, can_publish_sources=["microphone"] if speak else [],
        can_subscribe=hear, can_publish_data=False,
    )
    token = api.AccessToken(KEY, SECRET).with_identity(identity).with_ttl(datetime.timedelta(minutes=2)).with_grants(grants)
    return web.json_response({"token": token.to_jwt(), "url": URL, "room": chat, "role": "speaker" if speak else "listener"})


@routes.post("/bot/chat/{chat_id}/voice/join")
async def join(request):
    """Enter as a speaker. Starts the voice chat if there is none, as in the app."""
    bot, chat, refused = who(request)
    return refused or ticket(bot, chat, speak=True, hear=chat in MAY_LISTEN)


@routes.post("/bot/chat/{chat_id}/voice/listen")
async def listen(request):
    """Enter as a listener. Never starts a voice chat."""
    bot, chat, refused = who(request)
    if refused:
        return refused
    if chat not in MAY_LISTEN:
        return no(403, "listening_not_allowed")
    if not await is_active(request, chat):
        return no(409, "voice_not_active")
    return ticket(bot, chat, speak=False, hear=True)


@routes.post("/bot/chat/{chat_id}/voice/leave")
async def leave(request):
    """Safe to call twice, and after a crash."""
    bot, chat, refused = who(request)
    if refused:
        return refused
    if await is_active(request, chat) and bot in await people(request, chat):
        await request.app["lk"].room.remove_participant(api.RoomParticipantIdentity(room=chat, identity=bot))
    return web.json_response({"ok": True})


@routes.get("/bot/chat/{chat_id}/voice/status")
async def status(request):
    _, chat, refused = who(request)
    if refused:
        return refused
    active = await is_active(request, chat)
    return web.json_response({"active": active, "members": await people(request, chat) if active else []})


async def livekit(app):
    async with api.LiveKitAPI(URL.replace("ws", "http", 1), KEY, SECRET) as app["lk"]:
        yield


app = web.Application()
app.cleanup_ctx.append(livekit)
app.add_routes(routes)
if __name__ == "__main__":
    web.run_app(app, host="127.0.0.1", port=int(os.environ.get("PORT", 8080)))
