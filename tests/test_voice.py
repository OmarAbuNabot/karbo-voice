"""Two bots in one voice chat: one plays, the other hears. Started by tests/run.sh."""
import asyncio
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../python"))
import karbo_voice as kv  # noqa: E402
from karbo_voice import KarboVoice, VoiceError  # noqa: E402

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
        assert all(user == "bot:ana" for user, _ in heard)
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
        return {**await ask(method, chat, action), "token": "nonsense"}

    broken._call = bad_ticket
    assert await refused(broken.start("python")) is kv.ConnectionFailed

    a = await ana.start("python", on_join=lambda u: seen.append("+" + u), on_leave=lambda u: seen.append("-" + u))
    b = await ben.join("python", listen_only=True, on_audio=lambda u, p: heard.append((u, p)), on_close=closed.append)
    for _ in range(50):  # others see a newcomer once its connection is up
        await asyncio.sleep(0.1)
        if seen:
            break
    assert seen == ["+bot:ben"] and a.members == ["bot:ben"] and b.members == ["bot:ana"]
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
    assert len(closed) == 1 and not b.connected and "-bot:ben" in seen
    await b.leave()
    await a.leave()
    await a.leave()
    assert "bot:ana" not in (await ana.status("python"))["members"]

    # Open again, and close it for everyone.
    a, closed2 = await ana.start("python"), []
    b = await ben.join("python", on_close=closed2.append)
    assert await refused(b.end()) is kv.NotHelper and b.connected
    await a.end()
    await asyncio.sleep(0.5)
    assert await refused(a.play(f"{SOUNDS}/short.wav")) is kv.NotConnected
    assert len(closed2) == 1 and not b.connected and not (await ana.status("python"))["active"]
    await b.leave()
    left = [t for t in asyncio.all_tasks() if "Voice." in repr(t)]
    assert not left, left
    print("python: all good")


asyncio.run(main())
