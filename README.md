# karbo-voice

Voice chats for KarboAI bots. **[Try it in the browser](https://omarabunabot.github.io/karbo-voice/)**

A proposal with working code, not an official KarboAI project. Bots could open a voice chat, play sound in it, and hear it when the chat allows that.

The bot side is done, in Python and in Rust. Karbo's side is six small endpoints: their code is here too, with the docs for them.

> The endpoints do not exist yet. The code here ran only against a LiveKit server on one computer, never against Karbo. No user account is involved, only the bot token.

## What a bot developer writes

```python
player = Player("YOUR_BOT_TOKEN")

await player.play(chat_id, "song.mp3")   # goes into the voice chat by itself
await player.pause(chat_id)
await player.leave(chat_id)
```

That is all: `python/all_commands.py` and `rust/examples/all_commands.rs` go through every command. The bot token and the chat id are the only things they need. The library opens or joins the voice chat, fetches the LiveKit token, connects, connects again at the next `play` if the connection was lost, and keeps several chats apart. Rust is the same: `player.play(chat_id, "song.mp3").await?`.

## How it works

As far as we know, Karbo's voice chats run on LiveKit. If that is wrong, please tell us, because the rest depends on it.

1. The bot asks Karbo to let it into a voice chat, with its `Bot-Token`.
2. Karbo checks the bot and answers with a LiveKit address and a `voice_token`: a short-lived LiveKit token for that one room. It is not the bot token.
3. The bot connects to LiveKit with it. Sound goes straight between the bot and LiveKit, never through Karbo's API.

## What Karbo would add

| Request | Answer |
|---|---|
| `POST /bot/chat/{chat_id}/voice/start` opens a voice chat and enters it | `{"url", "voice_token", "room", "role": "speaker", "expires_in": 30}` |
| `POST /bot/chat/{chat_id}/voice/join` enters an open one | the same |
| `POST /bot/chat/{chat_id}/voice/listen` enters an open one without a microphone | the same, with `"role": "listener"` |
| `POST /bot/chat/{chat_id}/voice/leave` | `{"ok": true}`, also when the bot is already out |
| `POST /bot/chat/{chat_id}/voice/end` closes it for everyone | `{"ok": true}` |
| `GET /bot/chat/{chat_id}/voice/status` | `{"active": true, "members": ["user id", ...]}` |

`docs/voice-section.html` describes them in the style of your docs page, in English and Russian, ready to paste. Please have someone read the Russian.

## Connecting it

All the rules are in `server/voice.py`. It knows no web framework and no database. If your backend is not in Python, read it as the specification: it is short.

1. `pip install livekit-api`, and copy `server/voice.py` into your project.
2. Fill in five functions with your own code:

   ```python
   class MyKarbo:
       async def bot(self, token): ...             # the bot of a Bot-Token, or None
       async def chat(self, chat_id, bot_id): ...  # the chat, its organizer and helpers, or None
       async def voice_chats_of(self, bot_id): ... # the chats whose voice chats it is in now
       async def started(self, chat_id, bot_id): ...  # what you do when a person opens one
       async def ended(self, chat_id, bot_id): ...    # and when a person closes one
   ```

3. Create it once, and keep it open while the server runs:

   ```python
   async with VoiceChats(MyKarbo(), LIVEKIT_URL, LIVEKIT_API_KEY, LIVEKIT_API_SECRET) as voice:
   ```

4. Send the six requests to it. With aiohttp, `add_routes(app, voice)` in `server/app.py` does that. Elsewhere it is one line for each request:

   ```python
   status, headers, body = await voice.handle("start", bot_token, chat_id)
   ```

5. Point LiveKit's webhooks at `voice.webhook(body, authorization)`, and call `voice.remove(chat_id, bot_id)` when a bot is kicked from a chat, is banned, or gets a new token.

The LiveKit room is expected to have the chat id as its name, and people their user id as identity. If yours are named differently, change `_people` and `_ticket`.

## Several voice chats at once

A bot can be in the voice chats of up to 4 chats at the same time. That is the setting `chats_at_once`, change it as you like. Each has its own LiveKit room, its own token and its own connection, so playing, muting or leaving in one does not touch the others. In the libraries there is nothing to do for it: `player.play` with another chat id is another voice chat.

In our tests, opening one more room did not delay the sound of a bot that plays. A bot that listens in several rooms can hear the older ones up to two seconds late for some seconds after it enters a new one.

This needs the server to keep a set of voice chats for a bot, not a single one.

## Security

- **The LiveKit secret stays on your server.** Bots only get a token signed with it. Changing anything in a token breaks the signature.
- **A token opens very little:** one bot, one room, microphone only. No admin rights, no data messages, no other rooms.
- **It is short.** It is valid for 30 seconds. LiveKit itself allows about a minute more. A bot that is inside stays inside.
- **An old token does not bring a bot back.** The webhook checks every bot that comes in, and puts it out again if it is no longer in the chat.
- **It travels encrypted.** `VoiceChats` refuses a LiveKit address that is not `wss://`. LiveKit encrypts the sound on its way.
- **It is not kept.** Answers carry `Cache-Control: no-store`, and no token is ever written to the log.
- **Listening is off** until the organizer allows it. Before that, LiveKit sends the bot no sound at all. Switching it off again (`voice.listening_changed`) works at once for bots already inside.
- **There is a limit:** 20 entries a minute for each bot.

A LiveKit token is signed, not encrypted: whoever has it can read the bot id and the chat id in it, but cannot change them. Encrypting it once more would not help, because the bot has to hand the real one to LiveKit.

## Refusals

They come as `{"error": "..."}`, like everywhere in your API. Both libraries turn each one into its own error, so a bot can tell people what is wrong:

| Refusal | When | In Python and Rust |
|---|---|---|
| `401 invalid_token` | wrong bot token | `BadToken` |
| `403 bot_banned` | the bot is banned | `Banned` |
| `403 not_in_chat` | the bot is not in this chat | `NotInChat` |
| `403 chat_type_not_allowed` | not a group chat | `WrongChatType` |
| `403 not_organizer_or_helper` | `start` or `end`, but the bot is neither | `NotHelper` |
| `403 voice_invite_only` | `join` without an invitation | `InviteOnly` |
| `403 listening_not_allowed` | `listen`, but the chat does not allow it | `ListeningOff` |
| `409 voice_not_active` | `join` or `listen`, but there is no voice chat | `NoVoiceChat` |
| `409 already_in_realtime` | the bot is in 4 other voice chats already | `BusyElsewhere` |
| `429 rate_limit_exceeded` | too many requests, with `Retry-After` | `RateLimited` |
| `503 voice_unavailable` | LiveKit does not answer | `Unavailable` |

The rest is found by the libraries themselves: no connection, removed from the voice chat, no microphone as a listener, a missing or broken file, no ffmpeg.

## Questions for Karbo

- **Who may open and close a voice chat?** We kept what we know of the app's rule: the organizer or a helper. Is that right for bots too?
- **Listening:** we suggest that the app shows when a bot can hear.
- **The microphone icon:** does the app read it from LiveKit? If it uses an event of its own, a muted bot needs that event too.

## The bot side

`Player` is all that most bots need. It is the same in Python and Rust, where every call ends with `.await?`:

| | |
|---|---|
| `player.play(chat, "song.mp3")` | enter if needed, and play |
| `player.start(chat)` | enter without playing, or open the voice chat if there is none |
| `player.wait(chat)` | wait for the end of the file |
| `player.pause(chat)`, `resume`, `stop`, `mute`, `unmute` | |
| `player.volume(chat, 50)` | 0 to 100 |
| `player.members(chat)` | who else is here (LiveKit can take some seconds to show someone who came without a microphone) |
| `player.leave(chat)` | leave |
| `player.end(chat)` | close it for everyone |

To open a voice chat, the bot has to be the organizer or a helper. If nobody has opened one and the bot may not, `play` and `start` say so with `NotHelper`.

`KarboVoice` is the layer below, for bots that listen or want to know who comes and goes:

```python
def on_audio(user_id, pcm): ...   # 16-bit mono sound at 48 kHz

voice = await KarboVoice(TOKEN).join(chat_id, listen_only=True, on_audio=on_audio, on_join=print, on_leave=print)
```

A bot receives nobody's sound unless it asks with `on_audio` or `hear`. Nothing is recorded or stored.

Files:

- `python/karbo_voice.py`: the library. `python/bot.py`: a bot with commands.
- `rust/src/lib.rs`: the library. `rust/examples/bot.rs`: the same bot. It can move into karbo-rs as an optional `voice` feature, so bots without voice do not have to build LiveKit.
- `server/voice.py`: the rules and the tokens. `server/app.py`: the six routes, and a make-believe Karbo to try them.
- `docs/voice-section.html`: the section for your docs page. `docs/index.html`: the website, which shows that section and a demo.

The bots answer `!start !play !pause !resume !stop !volume 50 !mute !unmute !who !leave !end`. Only the organizer and helpers of the chat can use them.

## Try it

You need ffmpeg, [livekit-server](https://github.com/livekit/livekit/releases) and, for Rust on Linux, clang. No Karbo account is needed.

```sh
pip install aiohttp livekit livekit-api numpy
LIVEKIT=path/to/livekit-server sh tests/run.sh          # all, or add: server, python, rust
```

Two bots enter one voice chat. One plays, and the test measures what the other hears after every command. The server tests also try a forged token, an old one, a kicked bot and one bot in four voice chats at once.

Sound is mono for now. MIT licence.
