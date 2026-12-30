"""Karbo's side: every rule, every refusal, and what a ticket allows. Started by tests/run.sh."""
import asyncio
import base64
import dataclasses
import json
import os
import sys

import aiohttp
import numpy as np
from aiohttp import web

here = os.path.dirname(__file__)
sys.path[:0] = [os.path.join(here, "../server"), os.path.join(here, "../python")]
import app as demo  # noqa: E402
import karbo_voice as kv  # noqa: E402
from voice import VoiceChats  # noqa: E402

LK, KEY, SECRET = (os.environ[k] for k in ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET"))
SOUNDS, C = os.environ["SOUNDS"], "server"


async def refused(what):
    try:
        await what
    except kv.VoiceError as error:
        return type(error)
    raise AssertionError("it was allowed")


async def main():
    karbo = demo.PretendKarbo({"t-ana": "ana", "t-ben": "ben", "t-dj": "dj"}, {C: ["ana"], "other": []})
    voice = VoiceChats(karbo, LK, KEY, SECRET)
    runner = web.AppRunner(demo.make_app(voice))
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 17896)  # where run.sh sends the webhooks
    await site.start()
    url = "http://127.0.0.1:17896"
    ana, ben, dj = (kv.KarboVoice(t, url) for t in ("t-ana", "t-ben", "t-dj"))

    def chat(**change):
        karbo.chats[C] = dataclasses.replace(karbo.chats[C], **change)

    # A ticket: one bot, one room, half a minute, the microphone and nothing else.
    ticket = await ana._call("POST", C, "start")
    body = json.loads(base64.urlsafe_b64decode(ticket["voice_token"].split(".")[1] + "=="))
    assert (ticket["role"], ticket["room"], ticket["expires_in"], body["sub"]) == ("speaker", C, 30, "ana")
    assert 0 < body["exp"] - body["nbf"] <= 30
    rights = body["video"]
    assert rights["room"] == C and rights["canPublishSources"] == ["microphone"]
    assert rights["canPublishData"] is False and rights["canUpdateOwnMetadata"] is False
    assert not {"roomAdmin", "roomCreate", "roomList", "roomRecord"} & {k for k, v in rights.items() if v}
    assert karbo.news == [("started", C, "ana")]
    async with aiohttp.ClientSession(headers={"Bot-Token": "t-ana"}) as http:
        async with http.get(f"{url}/bot/chat/{C}/voice/status") as answer:
            assert answer.headers["Cache-Control"] == "no-store" and await answer.json() == {"active": False, "members": []}
        async with http.get(f"{url}/bot/chat/{C}/voice/start") as answer:
            assert answer.status == 405
        for forged in ({}, {"Authorization": ticket["voice_token"]}):
            async with http.post(f"{url}/livekit/webhook", data="{}", headers=forged) as answer:
                assert answer.status == 401
        async with http.post(f"{url}/bot/chat/nowhere/voice/join") as answer:
            assert answer.status == 403 and await answer.json() == {"error": "not_in_chat"}

    # Changing one letter of the rights breaks the signature.
    head, middle, signature = ticket["voice_token"].split(".")
    body["video"]["roomAdmin"] = True
    forged = f"{head}.{base64.urlsafe_b64encode(json.dumps(body).encode()).decode().rstrip('=')}.{signature}"
    try:
        await kv.rtc.Room().connect(LK, forged)
        raise AssertionError("a forged ticket was good")
    except kv.rtc.ConnectError:
        pass

    # Who may what.
    assert await refused(ben.start(C)) is kv.NotHelper
    assert await refused(ben.join(C)) is kv.NoVoiceChat
    a = await ana.start(C)
    chat(invite_only=True)
    assert await refused(ben.join(C)) is kv.InviteOnly
    chat(invited_ids=frozenset(["ben"]))
    await (await ben.join(C)).leave()
    chat(invite_only=False)
    karbo.busy["ben"] = {f"chat {n}" for n in range(4)}
    assert await refused(ben.join(C)) is kv.BusyElsewhere
    karbo.busy.clear()
    karbo.bots["t-ben"] = dataclasses.replace(karbo.bots["t-ben"], banned=True)
    assert await refused(ben.join(C)) is kv.Banned
    karbo.bots["t-ben"] = dataclasses.replace(karbo.bots["t-ben"], banned=False)
    chat(type=1)
    assert await refused(ana.start(C)) is kv.WrongChatType
    chat(type=3, bots_may_listen=False)
    assert await refused(ben.join(C, listen_only=True)) is kv.ListeningOff

    # Listening is off: a bot that asks for the sound gets none. Switched on, it does. Off again, it stops.
    heard, closed = [], []
    b = await ben.join(C, on_audio=lambda user, pcm: heard.append(pcm))

    async def loud():
        await asyncio.sleep(1)
        heard.clear()
        await asyncio.sleep(0.4)
        return float(np.abs(np.frombuffer(b"".join(heard), "<i2").astype(float)).max()) if heard else 0.0

    await a.play(f"{SOUNDS}/long.mp3")
    off = await loud()
    chat(bots_may_listen=True)
    await voice.listening_changed(C, True)
    on = await loud()
    d = await dj.join(C, listen_only=True, on_close=closed.append)
    chat(bots_may_listen=False)
    await voice.listening_changed(C, False)
    again = await loud()
    print(f"heard: not allowed {off:.0f}, allowed {on:.0f}, not allowed any more {again:.0f}")
    assert off == 0 and on > 1000 and again < 30
    assert len(closed) == 1 and not d.connected and b.connected, "a pure listener is taken out, a speaker stays"
    await d.leave()

    # Kicked from the chat. An old ticket does not bring it back.
    old = await ben._call("POST", C, "join")
    group = karbo.chat

    async def without_ben(chat_id, bot_id):
        return None if bot_id == "ben" else await group(chat_id, bot_id)

    karbo.chat = without_ben
    await voice.remove(C, "ben")
    await asyncio.sleep(0.5)
    assert not b.connected and a.connected
    again = kv.rtc.Room()
    await again.connect(old["url"], old["voice_token"])
    await asyncio.sleep(1)
    assert not again.isconnected() and await voice.handle("status", "t-ana", C) == (
        200, {"Cache-Control": "no-store"}, {"active": True, "members": ["ana"]})
    assert await refused(b.leave()) is kv.NotInChat
    karbo.chat = group
    karbo.news.clear()
    await a.end()
    await a._api._call("POST", C, "end")
    assert karbo.news == [("ended", C, "ana")], "closing twice is told once"

    # Gone between the look and the word to LiveKit.
    look, ghost = voice._people, type("Ghost", (), {"identity": "ana"})

    async def a_moment_ago(chat_id):
        return [ghost] if chat_id == "ghosts" else await look(chat_id)

    voice._people = a_moment_ago
    await voice.remove("ghosts", "ana")
    karbo.chats["ghosts"] = karbo.chats["other"]
    assert (await voice.handle("leave", "t-ana", "ghosts"))[0] == 200
    voice._people = look

    # One bot in four voice chats at once, and not in a fifth. What happens in one does not touch the others.
    voice._entries.clear()
    many = ("one", "two", "three", "four")
    karbo.chats.update({id: karbo.chats["other"] for id in (*many, "five")})
    for id in (*many, "five"):
        karbo.chats[id] = dataclasses.replace(karbo.chats[id], helper_ids=frozenset(["ana"]))
    ears, players, listeners = {id: [] for id in many}, {}, []
    for id in many:
        players[id] = await ana.start(id)
        listeners.append(await ben.join(id, listen_only=True, on_audio=lambda user, pcm, id=id: ears[id].append(pcm)))
        await players[id].play(f"{SOUNDS}/long.mp3")

    # A listener that has just entered more rooms can hear the older ones up to two seconds late for a while.
    async def levels(good):
        for _ in range(12):
            found = await listen()
            if good(found):
                break
        return found

    async def listen():
        await asyncio.sleep(0.3)
        [ear.clear() for ear in ears.values()]
        await asyncio.sleep(0.5)
        sound = (np.frombuffer(b"".join(ear), "<i2").astype(float) for ear in ears.values())
        return [round(float(np.abs(pcm).max())) if len(pcm) else 0 for pcm in sound]

    together = await levels(lambda now: min(now) > 1000)
    karbo.busy["ana"] = {id for id, player in players.items() if player.connected}
    assert await refused(ana.start("five")) is kv.BusyElsewhere
    players["one"].set_volume(25)
    players["two"].mute()
    changed = await levels(lambda now: now[1] < 30 and now[0] < 0.35 * together[0])
    await players["one"].leave()
    after = await levels(lambda now: now[0] < 30)
    karbo.busy["ana"] = {id for id, player in players.items() if player.connected}
    await (await ana.start("five")).end()
    karbo.busy.clear()
    print(f"four at once: {together}, one quiet and two muted: {changed}, one left: {after}")
    assert min(together) > 1000 and changed[1] < 30 and changed[2] > 1000
    assert 0.15 < changed[0] / together[0] < 0.35
    assert after[0] < 30 and after[2] > 1000 and players["two"].connected and players["three"].connected
    for id in ("two", "three", "four"):
        await players[id].end()
    for listener in listeners:
        await listener.leave()

    # Too many, then LiveKit away.
    voice._entries.clear()
    for _ in range(20):
        await ana._call("POST", C, "start")
    try:
        await ana._call("POST", C, "start")
        raise AssertionError("no limit")
    except kv.RateLimited as error:
        assert 0 < error.retry_after <= 61 and error.code == "rate_limit_exceeded"
    await ana.status(C)
    voice._entries.clear()
    lost = VoiceChats(karbo, "ws://127.0.0.1:9", KEY, SECRET)
    async with lost:
        status, _, body = await lost.handle("status", "t-ana", C)
    assert (status, body) == (503, {"error": "voice_unavailable"})
    assert type(kv.refusal(503, json.dumps(body))) is kv.Unavailable

    for bad in (("ws://example.com", SECRET), (LK, "short")):
        try:
            VoiceChats(karbo, bad[0], KEY, bad[1])
            raise AssertionError(bad)
        except ValueError:
            pass
    await runner.cleanup()
    print("server: all good")


asyncio.run(main())
