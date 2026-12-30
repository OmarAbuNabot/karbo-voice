# Voice chats for KarboAI bots

A proposal with working code. Bots could open a voice chat, play sound in it, and hear it when the chat allows that.

The bot side is done, in Python and in Rust. Karbo's side is six small endpoints.

> The endpoints do not exist yet. The code here ran only against a LiveKit server on one computer, never against Karbo. No user account is involved, only the bot token.

## How it works

As far as we know, Karbo's voice chats run on LiveKit. If that is wrong, please tell us, because the rest depends on it.

1. The bot asks Karbo to let it into a voice chat, with its `Bot-Token`.
2. Karbo checks the bot and answers with a LiveKit address and a short-lived token for that one room.
3. The bot connects to LiveKit with it. Sound goes straight between the bot and LiveKit, never through Karbo's API.

## What Karbo would add

| Request | Answer |
|---|---|
| `POST /bot/chat/{chat_id}/voice/start` opens a voice chat and enters it | `{"url", "token", "room", "role": "speaker"}` |
| `POST /bot/chat/{chat_id}/voice/join` enters an open one | the same |
| `POST /bot/chat/{chat_id}/voice/listen` enters an open one without a microphone | the same, with `"role": "listener"` |
| `POST /bot/chat/{chat_id}/voice/leave` | `{"ok": true}`, also when the bot is already out |
| `POST /bot/chat/{chat_id}/voice/end` closes it for everyone | `{"ok": true}` |
| `GET /bot/chat/{chat_id}/voice/status` | `{"active": true, "members": ["user id", ...]}` |

The names are only a suggestion. `server/reference.py` has all six in about 140 lines, and the tests use it.

Refusals come as `{"error": "..."}`. Both libraries turn each one into its own error, so a bot can tell people what is wrong:

| Refusal | When | In Python and Rust |
|---|---|---|
| `401 invalid_token` | wrong bot token | `BadToken` |
| `403 not_in_chat` | the bot is not in this chat | `NotInChat` |
| `403 not_organizer_or_helper` | `start` or `end`, but the bot is neither, as in the app | `NotHelper` |
| `403 listening_not_allowed` | `listen`, but the chat does not allow it | `ListeningOff` |
| `409 voice_not_active` | `join` or `listen`, but there is no voice chat | `NoVoiceChat` |
| `409 already_in_realtime` | the bot is in another voice chat, if only one is allowed | `BusyElsewhere` |
| `429` | too many requests | `RateLimited` |

The rest is found by the libraries themselves: no connection, removed from the voice chat, no microphone as a listener, a missing or broken file, no ffmpeg.

What goes into the LiveKit token:

| | Speaker | Listener |
|---|---|---|
| `roomJoin`, `room` | this chat only | this chat only |
| `canPublish` | yes, microphone only | no |
| `canSubscribe` | only if the chat allows listening | yes |
| `canPublishData` | no | no |
| identity | `bot:<bot id>` | `bot:<bot id>` |
| lifetime | 2 minutes, only needed to get in | the same |

Everything else needs no endpoint. Play, pause, stop, volume and mute happen in the bot. Mute is LiveKit's own mute, so everyone in the room is told.

## Questions for Karbo

- **Who may open and close a voice chat?** We kept what we know of the app's rule: the organizer or a helper. Is that right for bots too?
- **Several chats at once:** can one bot be in the voice chats of several chats at the same time? A music bot needs that.
- **Listening:** we suggest it is off until the organizer switches it on for that chat, and that the app shows when a bot can hear.
- **`voice_invite_only`:** should a bot need an invitation there too?
- **The microphone icon:** does the app read it from LiveKit? If it uses an event of its own, a muted bot needs that event too.

## The bot side

|  | Python | Rust |
|---|---|---|
| Open a voice chat | `voice = await api.start(chat)` | `let (voice, events) = api.start(chat, None).await?` |
| Enter an open one | `voice = await api.join(chat)` | `let (voice, events) = api.join(chat, Default::default()).await?` |
| Enter and only listen | `join(chat, listen_only=True, on_audio=f)` | `JoinOptions { listen_only: true, hear: Some(tx) }` |
| Play a file | `await voice.play("song.mp3")` | `voice.play("song.mp3").await?` |
| Wait for its end | `await voice.wait()` | `voice.wait().await?` |
| Pause, resume | `voice.pause()`, `voice.resume()` | the same |
| Stop | `await voice.stop()` | `voice.stop().await` |
| Volume, 0 to 100 | `voice.set_volume(50)` | the same |
| Mute, unmute | `voice.mute()`, `voice.unmute()` | the same |
| Who is here | `voice.members` | `voice.members()` |
| Someone came, left, or the bot was removed | `on_join`, `on_leave`, `on_close` | `events` |
| Leave | `await voice.leave()` | `voice.leave().await?` |
| Close it for everyone | `await voice.end()` | `voice.end().await?` |

A bot receives nobody's sound unless it asks with `on_audio` or `hear`. Nothing is recorded or stored.

Files:

- `python/karbo_voice.py`: the library. `python/bot.py`: a bot with commands.
- `rust/src/lib.rs`: the library. `rust/examples/bot.rs`: the same bot. It can move into karbo-rs as an optional `voice` feature, so bots without voice do not have to build LiveKit.
- `server/reference.py`: the six endpoints.

The bots answer `!start !join !listen !play !pause !resume !stop !volume 50 !mute !unmute !who !leave !end`. Only the organizer and helpers of the chat can use them.

## Try it

You need ffmpeg, [livekit-server](https://github.com/livekit/livekit/releases) and, for Rust on Linux, clang. No Karbo account is needed.

```sh
pip install aiohttp livekit livekit-api numpy
LIVEKIT=path/to/livekit-server sh tests/run.sh          # both, or add: python, rust
```

Two bots enter one voice chat. One plays, and the test measures what the other hears after every command.

Sound is mono for now. MIT licence.
