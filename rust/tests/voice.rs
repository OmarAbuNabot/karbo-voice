//! Two bots in one voice chat: one plays, the other hears. Started by tests/run.sh.
use karbo_voice::*;
use std::time::Duration;
use tokio::{sync::mpsc, time::{sleep, timeout}};

/// How loud half a second is, once what was on its way has arrived.
async fn loud(ear: &mut mpsc::Receiver<Sound>) -> f64 {
    sleep(Duration::from_millis(700)).await;
    while ear.try_recv().is_ok() {}
    let mut all = vec![];
    let _ = timeout(Duration::from_millis(500), async {
        while let Some(s) = ear.recv().await { assert_eq!(s.user_id, "ana"); all.extend(s.pcm); }
    }).await;
    if all.is_empty() { return 0.0; }
    (all.iter().map(|v| f64::from(*v).powi(2)).sum::<f64>() / all.len() as f64).sqrt()
}

#[tokio::test(flavor = "multi_thread")]
async fn everything() {
    let Ok(url) = std::env::var("KARBO_URL") else { return eprintln!("skipped: start it with tests/run.sh") };
    let dir = std::env::var("SOUNDS").unwrap();
    let file = |n: &str| format!("{dir}/{n}");
    let (ana, ben) = (KarboVoice::with_url("token-ana", &url).unwrap(), KarboVoice::with_url("token-ben", &url).unwrap());

    assert!(!ana.status("rust").await.unwrap().active);
    assert!(matches!(ben.join("rust", JoinOptions { listen_only: true, hear: None }).await.err().unwrap(), VoiceError::NoVoiceChat));
    assert!(matches!(ben.start("rust", None).await.err().unwrap(), VoiceError::NotHelper));
    assert!(matches!(ben.join("rust", Default::default()).await.err().unwrap(), VoiceError::NoVoiceChat));
    assert!(matches!(ana.join("elsewhere", Default::default()).await.err().unwrap(), VoiceError::NotInChat));
    assert!(matches!(ana.join("quiet/../rust", Default::default()).await.err().unwrap(), VoiceError::NotInChat));
    assert!(matches!(KarboVoice::with_url("wrong", &url).unwrap().status("rust").await.unwrap_err(), VoiceError::BadToken));

    let (a, mut seen) = ana.start("rust", None).await.unwrap();
    let (tx, mut ear) = mpsc::channel(500);
    let (b, mut closed) = ben.join("rust", JoinOptions { listen_only: true, hear: Some(tx) }).await.unwrap();
    assert_eq!(timeout(Duration::from_secs(3), seen.recv()).await.unwrap(), Some(Event::Joined("ben".into())));
    assert_eq!((a.members(), b.members()), (vec!["ben".to_owned()], vec!["ana".to_owned()]));
    let s = ana.status("rust").await.unwrap();
    assert!(s.active && s.members.len() == 2);
    assert!(matches!(b.play(file("long.mp3")).await, Err(VoiceError::ListenerOnly)));
    assert!(matches!(a.play(file("nothing.mp3")).await, Err(VoiceError::BadFile)));

    a.play(file("long.mp3")).await.unwrap();
    let full = loud(&mut ear).await;
    a.pause(); let paused = loud(&mut ear).await;
    a.resume(); let resumed = loud(&mut ear).await;
    a.set_volume(25); let low = loud(&mut ear).await;
    a.set_volume(100); a.mute(); let muted = loud(&mut ear).await;
    a.unmute(); let unmuted = loud(&mut ear).await;
    a.stop().await; let stopped = loud(&mut ear).await;
    println!("full {full:.0} paused {paused:.0} resumed {resumed:.0} low {low:.0} muted {muted:.0} unmuted {unmuted:.0} stopped {stopped:.0}");
    assert!(full > 1000.0 && (resumed / full - 1.0).abs() < 0.2 && (unmuted / full - 1.0).abs() < 0.2);
    assert!((low / full - 0.25).abs() < 0.1 && paused < 30.0 && muted < 30.0 && stopped < 30.0);

    a.play(file("short.wav")).await.unwrap();
    assert!(a.wait().await.unwrap());
    assert!(!a.wait().await.unwrap());
    a.play(file("broken.mp3")).await.unwrap();
    assert!(matches!(a.wait().await, Err(VoiceError::BadFile)));
    a.play(file("long.mp3")).await.unwrap(); a.pause();
    a.play(file("short.wav")).await.unwrap();
    assert!(timeout(Duration::from_secs(5), a.wait()).await.unwrap().unwrap(), "a new file is not paused");

    // Karbo takes the listener out.
    // As a speaker: it is open now.
    ben.join("rust", Default::default()).await.unwrap().0.leave().await.unwrap();
    assert!(matches!(timeout(Duration::from_secs(5), closed.recv()).await.unwrap(), Some(Event::Closed(_))));
    assert!(!b.is_connected());
    b.leave().await.unwrap();
    a.leave().await.unwrap();
    assert!(!ana.status("rust").await.unwrap().members.contains(&"ana".into()));

    // Open again, and close it for everyone.
    let (a, _) = ana.start("rust", None).await.unwrap();
    let (b, mut closed) = ben.join("rust", Default::default()).await.unwrap();
    a.end().await.unwrap();
    // Perhaps after the news that ana left.
    timeout(Duration::from_secs(5), async { while !matches!(closed.recv().await.unwrap(), Event::Closed(_)) {} }).await.unwrap();
    assert!(!b.is_connected());
    assert!(!ana.status("rust").await.unwrap().active);
    b.leave().await.unwrap();

    // The easy way: only chat ids.
    let player = Player::from(ana.clone());
    assert!(matches!(Player::from(ben.clone()).play("rust", file("short.wav")).await, Err(VoiceError::NotHelper)));
    assert!(matches!(player.pause("rust").await, Err(VoiceError::NotConnected)));
    player.leave("rust").await.unwrap();
    // Two commands at the same moment enter only once, and the file plays without start().
    let (played, first) = tokio::join!(player.play("rust", file("long.mp3")), player.start("rust"));
    played.unwrap();
    let first = first.unwrap();
    assert!(std::sync::Arc::ptr_eq(&first, &player.clone().start("rust").await.unwrap()));
    let (tx, mut ear) = mpsc::channel(500);
    let (b, _) = ben.join("rust", JoinOptions { listen_only: true, hear: Some(tx) }).await.unwrap();
    let playing = loud(&mut ear).await;
    player.pause("rust").await.unwrap(); let held = loud(&mut ear).await;
    player.resume("rust").await.unwrap(); player.volume("rust", 25).await.unwrap(); let quiet = loud(&mut ear).await;
    player.volume("rust", 100).await.unwrap(); player.mute("rust").await.unwrap(); let silent = loud(&mut ear).await;
    player.unmute("rust").await.unwrap(); let again = loud(&mut ear).await;
    player.stop("rust").await.unwrap(); let over = loud(&mut ear).await;
    println!("player: playing {playing:.0} paused {held:.0} low {quiet:.0} muted {silent:.0} unmuted {again:.0} stopped {over:.0}");
    assert!(playing > 1000.0 && (again / playing - 1.0).abs() < 0.2 && (quiet / playing - 0.25).abs() < 0.1);
    assert!(held < 30.0 && silent < 30.0 && over < 30.0);
    // Pausing works while something waits for the end.
    player.play("rust", file("short.wav")).await.unwrap();
    let (ended, paused) = tokio::join!(player.wait("rust"), async { player.pause("rust").await?; player.resume("rust").await });
    assert!(ended.unwrap() && paused.is_ok());
    assert_eq!(player.members("rust").await.unwrap(), ["ben"]);
    // The connection was lost: the next play brings it back.
    first.leave().await.unwrap();
    assert!(matches!(player.pause("rust").await, Err(VoiceError::NotConnected)));
    player.play("rust", file("short.wav")).await.unwrap();
    assert!(!std::sync::Arc::ptr_eq(&first, &player.start("rust").await.unwrap()));
    player.end("rust").await.unwrap();
    b.leave().await.unwrap();
    assert!(!ana.status("rust").await.unwrap().active);
}
