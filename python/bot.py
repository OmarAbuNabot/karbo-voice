"""A bot with voice commands: !join !listen !play !pause !resume !stop !volume 50 !mute !unmute !who !leave

    KARBO_TOKEN=... SOUND=song.mp3 python bot.py
"""
import asyncio
import os

import karbo

from karbo_voice import KarboVoice, VoiceError

TOKEN, SOUND = os.environ["KARBO_TOKEN"], os.environ["SOUND"]
api, rooms, busy = KarboVoice(TOKEN), {}, asyncio.Lock()


async def answer(chat_id, command, rest):
    voice = rooms.get(chat_id)
    if command in ("join", "listen"):
        if voice:
            return "I am already in."
        rooms[chat_id] = await api.join(
            chat_id, listen_only=command == "listen", on_close=lambda reason: rooms.pop(chat_id, None)
        )
        return "I am in."
    if command not in ("play", "pause", "resume", "stop", "volume", "mute", "unmute", "who", "leave"):
        return None
    if not voice:
        return "Bring me in first: !join"
    if command == "play":
        await voice.play(SOUND)
    elif command == "stop":
        await voice.stop()
    elif command == "volume":
        if not rest.isdecimal():
            return "Write a number from 0 to 100: !volume 50"
        voice.set_volume(int(rest))
    elif command == "who":
        return f"{len(voice.members)} here with me."
    elif command == "leave":
        del rooms[chat_id]
        await voice.leave()
    else:
        getattr(voice, command)()  # pause, resume, mute, unmute
    return "Done."


async def main():
    async with karbo.KarboBot(TOKEN) as bot:
        ws = karbo.KarboBotWS(TOKEN)
        me = await bot.get_me()

        @ws.on_message
        async def on_message(msg: karbo.Message):
            if msg.user_id == me.bot_id or not (msg.content or "").startswith("!"):
                return
            command, _, rest = msg.content[1:].strip().partition(" ")
            try:
                async with busy:
                    text = await answer(msg.chat_id, command, rest.strip())
            except VoiceError as error:
                print(error)
                text = "That did not work."
            if text:
                await bot.send_message(msg.chat_id, text)

        await ws.run_forever()


if __name__ == "__main__":
    asyncio.run(main())
