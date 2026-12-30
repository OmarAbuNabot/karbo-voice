"""A bot with voice commands: !start !join !listen !play !pause !resume !stop !volume 50 !mute !unmute !who !leave !end

    KARBO_TOKEN=... SOUND=song.mp3 python bot.py
"""
import asyncio
import os
from collections import defaultdict

import karbo

import karbo_voice as kv

TOKEN, SOUND = os.environ["KARBO_TOKEN"], os.environ["SOUND"]
# One voice for each chat, all at the same time. The lock is only for the commands of one chat.
api, rooms, busy = kv.KarboVoice(TOKEN), {}, defaultdict(asyncio.Lock)
COMMANDS = "start join listen play pause resume stop volume mute unmute who leave end".split()
ANSWERS = {
    kv.NotHelper: "Make me a helper of this chat first.",
    kv.NoVoiceChat: "There is no voice chat yet. Write !start",
    kv.ListeningOff: "The organizer has not allowed bots to listen here.",
    kv.BusyElsewhere: "I am in too many voice chats already. Send me out of one first.",
    kv.InviteOnly: "This voice chat is by invitation. Invite me first.",
    kv.WrongChatType: "I can only do that in a group chat.",
    kv.Unavailable: "Voice chats are not working right now.",
    kv.RateLimited: "Too fast. Try again in a moment.",
    kv.ConnectionFailed: "I could not connect. Try again.",
    kv.NotConnected: "I am not in the voice chat any more. Write !join",
    kv.ListenerOnly: "I am only listening. Write !leave, then !join",
    kv.BadFile: "I cannot play this file.",
}


async def answer(chat_id, command, rest):
    voice = rooms.get(chat_id)
    if command in ("start", "join", "listen"):
        if voice:
            return "I am already in."
        gone = lambda reason: rooms.pop(chat_id, None)  # noqa: E731
        if command == "start":
            rooms[chat_id] = await api.start(chat_id, on_close=gone)
        else:
            rooms[chat_id] = await api.join(chat_id, listen_only=command == "listen", on_close=gone)
        return "I am in."
    if not voice:
        return "Bring me in first: !start or !join"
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
    elif command == "end":
        await voice.end()
        rooms.pop(chat_id, None)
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
            if command not in COMMANDS:
                return
            try:
                # The person has to be the organizer or a helper too, not only the bot.
                chat = await bot.get_chat(msg.chat_id)
                if msg.user_id != chat.creator_user_id and msg.user_id not in chat.helper_ids:
                    text = "Only the organizer and helpers can do that."
                else:
                    async with busy[msg.chat_id]:
                        text = await answer(msg.chat_id, command, rest.strip())
            except kv.VoiceError as error:
                print(repr(error))
                text = ANSWERS.get(type(error), "That did not work.")
            await bot.send_message(msg.chat_id, text)

        await ws.run_forever()


if __name__ == "__main__":
    asyncio.run(main())
