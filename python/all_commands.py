"""Every command of Player, one after the other.

    KARBO_TOKEN=your-bot-token CHAT=chat-id SOUND=song.mp3 python all_commands.py
"""
import asyncio
import os

from karbo_voice import Player, VoiceError

CHAT, SOUND = os.environ["CHAT"], os.environ["SOUND"]
player = Player(os.environ["KARBO_TOKEN"], os.environ.get("KARBO_URL", "https://api.karboai.com"))


async def main():
    await player.start(CHAT)  # opens the voice chat, or enters the open one
    print("here with me:", await player.members(CHAT))

    await player.play(CHAT, SOUND)
    await asyncio.sleep(2)
    await player.pause(CHAT)
    await asyncio.sleep(1)
    await player.resume(CHAT)

    await player.volume(CHAT, 50)  # 0 to 100
    await player.mute(CHAT)  # everyone sees the bot as muted
    await asyncio.sleep(1)
    await player.unmute(CHAT)
    await player.stop(CHAT)

    await player.play(CHAT, SOUND)
    print("played to the end:", await player.wait(CHAT))

    await player.leave(CHAT)  # the others stay
    await player.start(CHAT)
    await player.end(CHAT)  # closed for everyone


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except VoiceError as error:
        print("Karbo or the voice chat said no:", error)
