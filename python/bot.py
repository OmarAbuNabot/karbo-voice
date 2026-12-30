"""A bot with voice commands: !start !play !pause !resume !stop !volume 50 !mute !unmute !who !leave !end

    KARBO_TOKEN=... SOUND=song.mp3 python bot.py
"""
import asyncio
import os

import karbo

import karbo_voice as kv

TOKEN, SOUND = os.environ["KARBO_TOKEN"], os.environ["SOUND"]
player = kv.Player(TOKEN)
COMMANDS = "start play pause resume stop volume mute unmute who leave end".split()
ANSWERS = {
    kv.NotHelper: "Make me a helper of this chat first.",
    kv.BusyElsewhere: "I am in too many voice chats already. Send me out of one first.",
    kv.InviteOnly: "This voice chat is by invitation. Invite me first.",
    kv.WrongChatType: "I can only do that in a group chat.",
    kv.Unavailable: "Voice chats are not working right now.",
    kv.RateLimited: "Too fast. Try again in a moment.",
    kv.ConnectionFailed: "I could not connect. Try again.",
    kv.NotConnected: "I am not in the voice chat. Write !start",
    kv.BadFile: "I cannot play this file.",
}


async def answer(chat_id, command, rest):
    if command == "play":
        await player.play(chat_id, SOUND)
    elif command == "volume":
        if not rest.isdecimal():
            return "Write a number from 0 to 100: !volume 50"
        await player.volume(chat_id, int(rest))
    elif command == "who":
        return f"{len(await player.members(chat_id))} here with me."
    else:
        await getattr(player, command)(chat_id)  # start, pause, resume, stop, mute, unmute, leave, end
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
                    text = await answer(msg.chat_id, command, rest.strip())
            except kv.VoiceError as error:
                print(repr(error))
                text = ANSWERS.get(type(error), "That did not work.")
            await bot.send_message(msg.chat_id, text)

        await ws.run_forever()


if __name__ == "__main__":
    asyncio.run(main())
