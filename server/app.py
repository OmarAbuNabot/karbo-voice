"""The six routes with aiohttp, and a make-believe Karbo to try them. In another framework only `route` changes.

LIVEKIT_URL, LIVEKIT_API_KEY, LIVEKIT_API_SECRET: your LiveKit server.
BOTS: {"token": "bot id"}, CHATS: {"chat id": [bots that are helpers there]}. Every bot is in every chat.
"""
import json
import os

from aiohttp import web

from voice import ACTIONS, Bot, Chat, VoiceChats


def add_routes(app, voice):
    """Put the six requests into an aiohttp application."""

    def route(action):
        async def answer(request):
            token, chat_id = request.headers.get("Bot-Token"), request.match_info["chat_id"]
            status, headers, body = await voice.handle(action, token, chat_id)
            return web.json_response(body, status=status, headers=headers)

        return answer

    for action, method in ACTIONS.items():
        app.router.add_route(method, f"/bot/chat/{{chat_id}}/voice/{action}", route(action))

    async def webhook(request):
        good = await voice.webhook(await request.text(), request.headers.get("Authorization"))
        return web.Response(status=200 if good else 401)

    app.router.add_post("/livekit/webhook", webhook)


class PretendKarbo:
    """Where your database would be."""

    def __init__(self, bots, chats):
        self.bots = {token: Bot(id, id.title()) for token, id in bots.items()}
        self.chats = {
            id: Chat(type=3, organizer_id="a person", helper_ids=frozenset(helpers), bots_may_listen=True)
            for id, helpers in chats.items()
        }
        self.busy, self.news = {}, []

    async def bot(self, token):
        return self.bots.get(token)

    async def chat(self, chat_id, bot_id):
        return self.chats.get(chat_id)

    async def voice_chats_of(self, bot_id):
        return self.busy.get(bot_id, set())

    async def started(self, chat_id, bot_id):
        self.news.append(("started", chat_id, bot_id))

    async def ended(self, chat_id, bot_id):
        self.news.append(("ended", chat_id, bot_id))


def make_app(voice):
    app = web.Application()
    add_routes(app, voice)

    async def connect(_):
        async with voice:
            yield

    app.cleanup_ctx.append(connect)
    return app


if __name__ == "__main__":
    env = os.environ
    karbo = PretendKarbo(json.loads(env["BOTS"]), json.loads(env["CHATS"]))
    voice = VoiceChats(karbo, env["LIVEKIT_URL"], env["LIVEKIT_API_KEY"], env["LIVEKIT_API_SECRET"])
    web.run_app(make_app(voice), host="127.0.0.1", port=int(env.get("PORT", 8080)))
