//! A bot with voice commands: !start !play !pause !resume !stop !volume 50 !mute !unmute !who !leave !end
//!
//! KARBO_TOKEN=... SOUND=song.mp3 cargo run --example bot
use karbo::{KarboBot, KarboBotWS};
use karbo_voice::{Player, VoiceError};

const COMMANDS: &str = " start play pause resume stop volume mute unmute who leave end ";

async fn answer(player: &Player, sound: &str, chat: &str, command: &str, rest: &str) -> Result<String, VoiceError> {
    match command {
        "start" => drop(player.start(chat).await?),
        "play" => player.play(chat, sound).await?,
        "pause" => player.pause(chat).await?,
        "resume" => player.resume(chat).await?,
        "stop" => player.stop(chat).await?,
        "mute" => player.mute(chat).await?,
        "unmute" => player.unmute(chat).await?,
        "volume" => match rest.parse() {
            Ok(percent) => player.volume(chat, percent).await?,
            Err(_) => return Ok("Write a number from 0 to 100: !volume 50".into()),
        },
        "who" => return Ok(format!("{} here with me.", player.members(chat).await?.len())),
        "end" => player.end(chat).await?,
        _ => player.leave(chat).await?,
    }
    Ok("Done.".into())
}

fn explain(error: &VoiceError) -> &'static str {
    match error {
        VoiceError::NotHelper => "Make me a helper of this chat first.",
        VoiceError::BusyElsewhere => "I am in too many voice chats already. Send me out of one first.",
        VoiceError::InviteOnly => "This voice chat is by invitation. Invite me first.",
        VoiceError::WrongChatType => "I can only do that in a group chat.",
        VoiceError::Unavailable => "Voice chats are not working right now.",
        VoiceError::RateLimited { .. } => "Too fast. Try again in a moment.",
        VoiceError::Http(_) | VoiceError::Room(_) => "I could not connect. Try again.",
        VoiceError::NotConnected => "I am not in the voice chat. Write !start",
        VoiceError::BadFile => "I cannot play this file.",
        _ => "That did not work.",
    }
}

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    let (token, sound) = (std::env::var("KARBO_TOKEN")?, std::env::var("SOUND")?);
    let (bot, player) = (KarboBot::new(&token)?, Player::new(&token)?);
    let mut ws = KarboBotWS::new(&token);
    ws.on_message(move |message| {
        let (bot, player, sound) = (bot.clone(), player.clone(), sound.clone());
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
                Ok(_) => answer(&player, &sound, &message.chat_id, command, rest).await.unwrap_or_else(|error| {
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
