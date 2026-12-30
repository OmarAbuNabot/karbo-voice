//! A bot with voice commands: !start !join !listen !play !pause !resume !stop !volume 50 !mute !unmute !who !leave !end
//!
//! KARBO_TOKEN=... SOUND=song.mp3 cargo run --example bot
use karbo::{KarboBot, KarboBotWS};
use karbo_voice::{JoinOptions, KarboVoice, Voice, VoiceError};
use std::{collections::HashMap, sync::Arc};
use tokio::sync::Mutex;

type Rooms = Arc<Mutex<HashMap<String, Voice>>>;

async fn answer(api: &KarboVoice, rooms: &Rooms, sound: &str, chat: &str, command: &str, rest: &str) -> Result<Option<String>, VoiceError> {
    let mut rooms = rooms.lock().await;
    // The voice chat was ended, or someone removed the bot.
    if rooms.get(chat).is_some_and(|v| !v.is_connected()) {
        rooms.remove(chat);
    }
    if matches!(command, "start" | "join" | "listen") {
        if rooms.contains_key(chat) {
            return Ok(Some("I am already in.".into()));
        }
        let (voice, _events) = if command == "start" {
            api.start(chat, None).await?
        } else {
            api.join(chat, JoinOptions { listen_only: command == "listen", ..Default::default() }).await?
        };
        rooms.insert(chat.into(), voice);
        return Ok(Some("I am in.".into()));
    }
    if !matches!(command, "play" | "pause" | "resume" | "stop" | "volume" | "mute" | "unmute" | "who" | "leave" | "end") {
        return Ok(None);
    }
    let Some(voice) = rooms.get(chat) else {
        return Ok(Some("Bring me in first: !start or !join".into()));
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
            Err(_) => return Ok(Some("Write a number from 0 to 100: !volume 50".into())),
        },
        "who" => return Ok(Some(format!("{} here with me.", voice.members().len()))),
        "end" => {
            if let Some(voice) = rooms.remove(chat) {
                voice.end().await?;
            }
        }
        _ => {
            if let Some(voice) = rooms.remove(chat) {
                voice.leave().await?;
            }
        }
    }
    Ok(Some("Done.".into()))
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
            let text = match answer(&api, &rooms, &sound, &message.chat_id, command, rest).await {
                Ok(None) => return,
                Ok(Some(text)) => text,
                Err(error) => {
                    eprintln!("{error}");
                    match error {
                        VoiceError::Refused { status: 409, .. } => "There is no voice chat yet. Open one, or write !start",
                        VoiceError::Refused { body, .. } if body.contains("not_organizer_or_helper") => "Make me a helper first.",
                        _ => "That did not work.",
                    }
                    .into()
                }
            };
            if let Err(error) = bot.reply(&message, text.as_str()).await {
                eprintln!("could not answer: {error}");
            }
        }
    });
    ws.run_forever().await?;
    Ok(())
}
