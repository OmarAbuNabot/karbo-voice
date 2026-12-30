"""Two bots in one voice chat: one plays, the other hears. Started by tests/run.sh."""
import asyncio
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../python"))
import karbo_voice as kv  # noqa: E402
from karbo_voice import KarboVoice, Player, VoiceError  # noqa: E402

URL, SOUNDS = os.environ["KARBO_URL"], os.environ["SOUNDS"]


async def refused(what):
    try:
        await what
    except VoiceError as error:
        assert str(error)
        return type(error)
    raise AssertionError("it was allowed")


async def main():
    ana, ben, heard, seen, closed = KarboVoice("token-ana", URL), KarboVoice("token-ben", URL), [], [], []

    async def loud():
        await asyncio.sleep(0.7)
        heard.clear()
        await asyncio.sleep(0.5)
        assert all(user == "ana" for user, _ in heard)
        pcm = np.frombuffer(b"".join(p for _, p in heard), "<i2").astype(float)
        return float(np.sqrt((pcm**2).mean())) if len(pcm) else 0.0

    assert not (await ana.status("python"))["active"]
    assert await refused(ben.join("python", listen_only=True)) is kv.NoVoiceChat
    assert await refused(ben.start("python")) is kv.NotHelper
    assert await refused(ben.join("python")) is kv.NoVoiceChat
    assert await refused(ana.join("elsewhere")) is kv.NotInChat
    assert await refused(ana.join("quiet/../python")) is kv.NotInChat
    assert await refused(KarboVoice("wrong", URL).status("python")) is kv.BadToken
    assert await refused(KarboVoice("x", "http://127.0.0.1:9").status("python")) is kv.ConnectionFailed
    busy = kv.refusal(409, '{"error": "already_in_realtime"}')
    assert type(busy) is kv.BusyElsewhere and (busy.status, busy.code) == (409, "already_in_realtime")
    slow = kv.refusal(429, "slow down", "7")
    assert type(slow) is kv.RateLimited and slow.retry_after == 7
    assert type(kv.refusal(502, "<html>")) is VoiceError and type(kv.refusal(400, '{"error": {}}')) is VoiceError

    # The voice server does not know the ticket.
    broken, ask = KarboVoice("token-ana", URL), ana._call

    async def bad_ticket(method, chat, action):
        return {**await ask(method, chat, action), "voice_token": "nonsense"}

    broken._call = bad_ticket
    assert await refused(broken.start("python")) is kv.ConnectionFailed

    a = await ana.start("python", on_join=lambda u: seen.append("+" + u), on_leave=lambda u: seen.append("-" + u))
    b = await ben.join("python", listen_only=True, on_audio=lambda u, p: heard.append((u, p)), on_close=closed.append)
    for _ in range(50):  # others see a newcomer once its connection is up
        await asyncio.sleep(0.1)
        if seen:
            break
    assert seen == ["+ben"] and a.members == ["ben"] and b.members == ["ana"]
    status = await ana.status("python")
    assert status["active"] and len(status["members"]) == 2
    assert await refused(b.play("x")) is kv.ListenerOnly
    assert await refused(a.play(f"{SOUNDS}/nothing.mp3")) is kv.BadFile

    await a.play(f"{SOUNDS}/long.mp3")
    full = await loud()
    a.pause(); paused = await loud()
    a.resume(); resumed = await loud()
    a.set_volume(25); low = await loud()
    a.set_volume(100); a.mute(); muted = await loud()
    a.unmute(); unmuted = await loud()
    await a.stop(); stopped = await loud()
    print(*(f"{k} {v:.0f}" for k, v in dict(full=full, paused=paused, resumed=resumed, low=low, muted=muted, unmuted=unmuted, stopped=stopped).items()))
    assert full > 1000 and abs(resumed / full - 1) < 0.2 and abs(unmuted / full - 1) < 0.2
    assert abs(low / full - 0.25) < 0.1 and max(paused, muted, stopped) < 30

    await a.play(f"{SOUNDS}/short.wav")
    assert await a.wait() is True
    await a.play(f"{SOUNDS}/broken.mp3")
    assert await refused(a.wait()) is kv.BadFile
    await a.play(f"{SOUNDS}/long.mp3"); a.pause()
    await a.play(f"{SOUNDS}/short.wav")
    assert await asyncio.wait_for(a.wait(), 5) is True, "a new file is not paused"

    # Karbo takes the listener out.
    await (await ben.join("python")).leave()  # as a speaker: it is open now
    await asyncio.sleep(0.5)
    assert len(closed) == 1 and not b.connected and "-ben" in seen
    await b.leave()
    await a.leave()
    await a.leave()
    assert "ana" not in (await ana.status("python"))["members"]

    # Open again, and close it for everyone.
    a, closed2 = await ana.start("python"), []
    b = await ben.join("python", on_close=closed2.append)
    assert await refused(b.end()) is kv.NotHelper and b.connected
    await a.end()
    await asyncio.sleep(0.5)
    assert await refused(a.play(f"{SOUNDS}/short.wav")) is kv.NotConnected
    assert len(closed2) == 1 and not b.connected and not (await ana.status("python"))["active"]
    await b.leave()

    # The easy way: only chat ids.
    player, heard2 = Player("token-ana", URL), []
    assert await refused(Player("token-ben", URL).play("python", f"{SOUNDS}/short.wav")) is kv.NotHelper
    assert await refused(player.pause("python")) is kv.NotConnected
    await player.leave("python")
    # Two commands at the same moment enter only once, and the file plays without start().
    await asyncio.gather(player.play("python", f"{SOUNDS}/long.mp3"), player.start("python"))
    b = await ben.join("python", listen_only=True, on_audio=lambda u, p: heard2.append((u, p)))
    first, heard = await player.start("python"), heard2
    assert first is await player.start("python")
    playing = await loud()
    for _ in range(80):  # LiveKit can take some seconds to tell others about someone without a microphone
        if await player.members("python"):
            break
        await asyncio.sleep(0.1)
    assert await player.members("python") == ["ben"]
    await player.pause("python"); held = await loud()
    await player.resume("python"); await player.volume("python", 25); quiet = await loud()
    await player.volume("python", 100); await player.mute("python"); silent = await loud()
    await player.unmute("python"); again = await loud()
    await player.stop("python"); over = await loud()
    print(f"player: playing {playing:.0f} paused {held:.0f} low {quiet:.0f} muted {silent:.0f} unmuted {again:.0f} stopped {over:.0f}")
    assert playing > 1000 and abs(again / playing - 1) < 0.2 and abs(quiet / playing - 0.25) < 0.1 and max(held, silent, over) < 30
    await player.play("python", f"{SOUNDS}/short.wav")
    assert await player.wait("python") is True
    # Thrown out from outside: the next play brings it back.
    await ana._call("POST", "python", "leave")
    await asyncio.sleep(0.5)
    assert await refused(player.pause("python")) is kv.NotConnected
    await player.play("python", f"{SOUNDS}/short.wav")
    assert await player.start("python") is not first
    await player.leave("python")
    assert (await ana.status("python"))["members"] == ["ben"]
    await player.play("python", f"{SOUNDS}/long.mp3")
    await player.end("python")
    await b.leave()
    assert not (await ana.status("python"))["active"]
    left = [t for t in asyncio.all_tasks() if "Voice." in repr(t)]
    assert not left, left
    print("python: all good")


asyncio.run(main())
