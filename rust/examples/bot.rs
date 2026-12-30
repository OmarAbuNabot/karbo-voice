//! A bot with voice commands: !start !join !listen !play !pause !resume !stop !volume 50 !mute !unmute !who !leave !end
//!
//! KARBO_TOKEN=... SOUND=song.mp3 cargo run --example bot
use karbo::{KarboBot, KarboBotWS};
use karbo_voice::{JoinOptions, KarboVoice, Voice, VoiceError};
use std::{collections::HashMap, sync::Arc};
use tokio::sync::Mutex;

const COMMANDS: &str = " start join listen play pause resume stop volume mute unmute who leave end ";
/// One voice for each chat, all at the same time. A slow command in one chat does not hold up the others.
type Rooms = Arc<Mutex<HashMap<String, Arc<Mutex<Option<Voice>>>>>>;

async fn answer(api: &KarboVoice, rooms: &Rooms, sound: &str, chat: &str, command: &str, rest: &str) -> Result<String, VoiceError> {
    let room = rooms.lock().await.entry(chat.into()).or_default().clone();
    let mut room = room.lock().await;
    // The voice chat was ended, or someone removed the bot.
    if room.as_ref().is_some_and(|v| !v.is_connected()) {
        *room = None;
    }
    if matches!(command, "start" | "join" | "listen") {
        if room.is_some() {
            return Ok("I am already in.".into());
        }
        let (voice, _events) = if command == "start" {
            api.start(chat, None).await?
        } else {
            api.join(chat, JoinOptions { listen_only: command == "listen", ..Default::default() }).await?
        };
        *room = Some(voice);
        return Ok("I am in.".into());
    }
    let Some(voice) = room.as_ref() else {
        return Ok("Bring me in first: !start or !join".into());
    };
    match command {
        "play" => voice.play(sound).await?,
        "pause" => voice.pause(),
        "resume" => voice.resume(),
        "stop" => voice.stop().await,
        "mute" => voice.mute(),
        "unmute" => voice.unmute(),
        "volume" => match rest.parse() {
            Ok(percent) => voice.set_volume(percent),
            Err(_) => return Ok("Write a number from 0 to 100: !volume 50".into()),
        },
        "who" => return Ok(format!("{} here with me.", voice.members().len())),
        "end" => {
            if let Some(voice) = room.take() {
                voice.end().await?;
            }
        }
        _ => {
            if let Some(voice) = room.take() {
                voice.leave().await?;
            }
        }
    }
    Ok("Done.".into())
}

fn explain(error: &VoiceError) -> &'static str {
    match error {
        VoiceError::NotHelper => "Make me a helper of this chat first.",
        VoiceError::NoVoiceChat => "There is no voice chat yet. Write !start",
        VoiceError::ListeningOff => "The organizer has not allowed bots to listen here.",
        VoiceError::BusyElsewhere => "I am in too many voice chats already. Send me out of one first.",
        VoiceError::InviteOnly => "This voice chat is by invitation. Invite me first.",
        VoiceError::WrongChatType => "I can only do that in a group chat.",
        VoiceError::Unavailable => "Voice chats are not working right now.",
        VoiceError::RateLimited { .. } => "Too fast. Try again in a moment.",
        VoiceError::Http(_) | VoiceError::Room(_) => "I could not connect. Try again.",
        VoiceError::NotConnected => "I am not in the voice chat any more. Write !join",
        VoiceError::ListenerOnly => "I am only listening. Write !leave, then !join",
        VoiceError::BadFile => "I cannot play this file.",
        _ => "That did not work.",
    }
}

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    let (token, sound) = (std::env::var("KARBO_TOKEN")?, std::env::var("SOUND")?);
    let (bot, api, rooms) = (KarboBot::new(&token)?, KarboVoice::new(&token)?, Rooms::default());
    let mut ws = KarboBotWS::new(&token);
    ws.on_message(move |message| {
        let (bot, api, rooms, sound) = (bot.clone(), api.clone(), rooms.clone(), sound.clone());
        async move {
            // Never answer other bots, or two bots can talk to each other forever.
            if message.author.as_ref().is_some_and(|a| a.is_api_bot) {
                return;
            }
            let Some((command, rest)) = message.command("!") else { return };
            if !COMMANDS.split_whitespace().any(|c| c == command) {
                return;
            }
            // The person has to be the organizer or a helper too, not only the bot.
            let text = match bot.get_chat(&message.chat_id).await {
                Err(error) => return eprintln!("could not look at the chat: {error}"),
                Ok(chat) if chat.creator_user_id != message.user_id && !chat.helper_ids.contains(&message.user_id) => {
                    "Only the organizer and helpers can do that.".into()
                }
                Ok(_) => answer(&api, &rooms, &sound, &message.chat_id, command, rest).await.unwrap_or_else(|error| {
                    eprintln!("{error}");
                    explain(&error).into()
                }),
            };
            if let Err(error) = bot.reply(&message, text.as_str()).await {
                eprintln!("could not answer: {error}");
            }
        }
    });
    ws.run_forever().await?;
    Ok(())
}
