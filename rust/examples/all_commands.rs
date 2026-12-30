//! Every command of `Player`, one after the other.
//!
//! KARBO_TOKEN=your-bot-token CHAT=chat-id SOUND=song.mp3 cargo run --example all_commands
use karbo_voice::{KarboVoice, Player};
use std::{env::var, time::Duration};
use tokio::time::sleep;

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    let (token, chat, sound) = (var("KARBO_TOKEN")?, var("CHAT")?, var("SOUND")?);
    let player = match var("KARBO_URL") {
        Ok(test_server) => Player::from(KarboVoice::with_url(token, &test_server)?),
        Err(_) => Player::new(token)?,
    };
    let second = Duration::from_secs(1);

    player.start(&chat).await?; // opens the voice chat, or enters the open one
    println!("here with me: {:?}", player.members(&chat).await?);

    player.play(&chat, &sound).await?;
    sleep(2 * second).await;
    player.pause(&chat).await?;
    sleep(second).await;
    player.resume(&chat).await?;

    player.volume(&chat, 50).await?; // 0 to 100
    player.mute(&chat).await?; // everyone sees the bot as muted
    sleep(second).await;
    player.unmute(&chat).await?;
    player.stop(&chat).await?;

    player.play(&chat, &sound).await?;
    println!("played to the end: {}", player.wait(&chat).await?);

    player.leave(&chat).await?; // the others stay
    player.start(&chat).await?;
    player.end(&chat).await?; // closed for everyone
    Ok(())
}
