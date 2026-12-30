//! Voice chats for KarboAI bots.
//!
//! ```no_run
//! # async fn f() -> karbo_voice::Result<()> {
//! let player = karbo_voice::Player::new("YOUR_BOT_TOKEN")?;
//! player.play("chat id", "song.mp3").await?; // goes into the voice chat by itself
//! player.pause("chat id").await?;
//! player.leave("chat id").await
//! # }
//! ```
//! [`Player`] is all that most bots need. [`KarboVoice`] below it is for bots that listen, or want to know who comes
//! and goes.
//!
//! Needs ffmpeg on the computer.
#![forbid(unsafe_code)]
use futures_util::StreamExt;
use livekit::options::TrackPublishOptions;
use livekit::prelude::*;
use livekit::webrtc::audio_frame::AudioFrame;
use livekit::webrtc::audio_source::{native::NativeAudioSource, AudioSourceOptions};
use livekit::webrtc::audio_stream::native::NativeAudioStream;
use reqwest::{Client, Method, Url};
use serde::{de::DeserializeOwned, Deserialize};
use std::sync::Arc;
use std::{collections::HashMap, ffi::OsString, path::Path, process::Stdio, time::Duration};
use tokio::process::{Child, Command};
use tokio::sync::{mpsc, watch, Mutex};
use tokio::{io::AsyncReadExt, task::JoinHandle, time::timeout};

/// Samples per second, both ways. Always 16-bit mono.
pub const RATE: u32 = 48_000;
/// 20 ms.
const FRAME: usize = RATE as usize / 50;

#[derive(Debug, thiserror::Error)]
pub enum VoiceError {
    #[error("the bot token is wrong")]
    BadToken,
    #[error("the bot is not in this chat")]
    NotInChat,
    #[error("only the organizer or a helper may open or close a voice chat")]
    NotHelper,
    #[error("this chat does not allow bots to listen")]
    ListeningOff,
    #[error("this voice chat is by invitation, and the bot has none")]
    InviteOnly,
    #[error("bots can use voice chats only in public and private group chats")]
    WrongChatType,
    #[error("the bot is banned")]
    Banned,
    #[error("voice chats are not working at the moment")]
    Unavailable,
    #[error("there is no open voice chat")]
    NoVoiceChat,
    #[error("the bot is already in as many voice chats as it may be at once")]
    BusyElsewhere,
    #[error("too many requests")]
    RateLimited { retry_after: Option<Duration> },
    /// Any other answer of Karbo that is not a yes.
    #[error("Karbo answered {status}: {body}")]
    Refused { status: u16, body: String },
    #[error("Karbo could not be reached: {0}")]
    Http(#[from] reqwest::Error),
    #[error("could not enter the voice chat: {0}")]
    Room(String),
    #[error("the bot entered as a listener, so it has no microphone")]
    ListenerOnly,
    #[error("the bot is not in the voice chat")]
    NotConnected,
    #[error("ffmpeg could not start: {0}")]
    Ffmpeg(std::io::Error),
    #[error("the file is missing, or it has no sound that ffmpeg can read")]
    BadFile,
    #[error("invalid address or chat id")]
    BadAddress,
}
impl VoiceError {
    /// The error for an answer of Karbo that is not a yes.
    fn refusal(status: u16, body: String, retry_after: Option<Duration>) -> Self {
        #[derive(Deserialize)]
        struct Reason {
            error: String,
        }
        let code = serde_json::from_str::<Reason>(&body).map(|r| r.error).unwrap_or_default();
        match (code.as_str(), status) {
            ("invalid_token", _) | (_, 401) => Self::BadToken,
            ("not_in_chat", _) => Self::NotInChat,
            ("not_organizer_or_helper", _) => Self::NotHelper,
            ("listening_not_allowed", _) => Self::ListeningOff,
            ("voice_not_active", _) => Self::NoVoiceChat,
            ("voice_invite_only", _) => Self::InviteOnly,
            ("chat_type_not_allowed", _) => Self::WrongChatType,
            ("bot_banned", _) => Self::Banned,
            ("voice_unavailable", _) => Self::Unavailable,
            ("already_in_realtime", _) => Self::BusyElsewhere,
            (_, 429) => Self::RateLimited { retry_after },
            _ => Self::Refused { status, body: body.chars().take(300).collect() },
        }
    }
}
pub type Result<T> = std::result::Result<T, VoiceError>;

#[derive(Debug, Clone, Deserialize)]
pub struct Status {
    pub active: bool,
    #[serde(default)]
    pub members: Vec<String>,
}

#[derive(Debug, Clone, PartialEq)]
pub enum Event {
    /// Someone came in.
    Joined(String),
    /// Someone left.
    Left(String),
    /// The bot is out, and not because it called [`Voice::leave`].
    Closed(String),
}

/// What one person said: 16-bit mono at [`RATE`].
#[derive(Debug, Clone)]
pub struct Sound {
    pub user_id: String,
    pub pcm: Vec<i16>,
}

#[derive(Default)]
pub struct JoinOptions {
    /// Enter without a microphone.
    pub listen_only: bool,
    /// Where to send what people say. Without it the bot receives nobody's sound.
    /// Sound is dropped while the channel is full.
    pub hear: Option<mpsc::Sender<Sound>>,
}

#[derive(Deserialize)]
struct Ticket {
    url: String,
    voice_token: String,
}

type Slot = Arc<Mutex<Option<Arc<Voice>>>>;

/// Sound in voice chats, with nothing to keep: every call only takes the chat id. One per bot is enough; clones share
/// the same voice chats.
///
/// [`play`](Self::play) and [`start`](Self::start) go into the voice chat if the bot is not in it, and open one if there
/// is none. To open one, the bot has to be the organizer or a helper. The others fail with [`VoiceError::NotConnected`]
/// if the bot is not in.
#[derive(Clone)]
pub struct Player {
    api: KarboVoice,
    slots: Arc<Mutex<HashMap<String, Slot>>>,
}

impl Player {
    pub fn new(token: impl Into<String>) -> Result<Self> {
        KarboVoice::new(token).map(Self::from)
    }
    /// Be in the voice chat. Returns its [`Voice`], always the same one while the bot is in.
    pub async fn start(&self, chat_id: &str) -> Result<Arc<Voice>> {
        let slot = self.slot(chat_id).await;
        let mut slot = slot.lock().await;
        if let Some(voice) = slot.as_ref().filter(|v| v.is_connected()) {
            return Ok(voice.clone());
        }
        let (voice, _) = match self.api.join(chat_id, JoinOptions::default()).await {
            Err(VoiceError::NoVoiceChat) => self.api.start(chat_id, None).await?,
            entered => entered?,
        };
        Ok(slot.insert(Arc::new(voice)).clone())
    }
    /// Play an audio file from this computer, in place of what is playing. Returns when it starts.
    pub async fn play(&self, chat_id: &str, file: impl AsRef<Path>) -> Result<()> {
        self.start(chat_id).await?.play(file).await
    }
    /// Wait for the end. `true`: it played to the end. `false`: stopped, or nothing was playing.
    pub async fn wait(&self, chat_id: &str) -> Result<bool> {
        self.voice(chat_id).await?.wait().await
    }
    pub async fn pause(&self, chat_id: &str) -> Result<()> {
        self.voice(chat_id).await.map(|v| v.pause())
    }
    pub async fn resume(&self, chat_id: &str) -> Result<()> {
        self.voice(chat_id).await.map(|v| v.resume())
    }
    pub async fn stop(&self, chat_id: &str) -> Result<()> {
        self.voice(chat_id).await?.stop().await;
        Ok(())
    }
    /// 0 to 100.
    pub async fn volume(&self, chat_id: &str, percent: u8) -> Result<()> {
        self.voice(chat_id).await.map(|v| v.set_volume(percent))
    }
    pub async fn mute(&self, chat_id: &str) -> Result<()> {
        self.voice(chat_id).await.map(|v| v.mute())
    }
    pub async fn unmute(&self, chat_id: &str) -> Result<()> {
        self.voice(chat_id).await.map(|v| v.unmute())
    }
    /// The ids of everyone else in the voice chat.
    pub async fn members(&self, chat_id: &str) -> Result<Vec<String>> {
        self.voice(chat_id).await.map(|v| v.members())
    }
    /// Leave the voice chat. Does nothing if the bot is not in.
    pub async fn leave(&self, chat_id: &str) -> Result<()> {
        let slot = self.slot(chat_id).await;
        let mut slot = slot.lock().await;
        match slot.take() {
            Some(voice) => voice.leave().await,
            None => Ok(()),
        }
    }
    /// Close the voice chat for everyone. The bot has to be the organizer or a helper.
    pub async fn end(&self, chat_id: &str) -> Result<()> {
        let slot = self.slot(chat_id).await;
        let mut slot = slot.lock().await;
        self.api.call(Method::POST, chat_id, "end").await?;
        match slot.take() {
            Some(voice) => voice.leave().await,
            None => Ok(()),
        }
    }

    async fn slot(&self, chat_id: &str) -> Slot {
        self.slots.lock().await.entry(chat_id.into()).or_default().clone()
    }
    async fn voice(&self, chat_id: &str) -> Result<Arc<Voice>> {
        let slot = self.slot(chat_id).await;
        let slot = slot.lock().await;
        slot.as_ref().filter(|v| v.is_connected()).cloned().ok_or(VoiceError::NotConnected)
    }
}
impl From<KarboVoice> for Player {
    fn from(api: KarboVoice) -> Self {
        Self { api, slots: Arc::default() }
    }
}

/// The voice endpoints. One per bot is enough; clones are cheap.
#[derive(Clone)]
pub struct KarboVoice {
    http: Client,
    base: Url,
    token: String,
}

impl KarboVoice {
    pub fn new(token: impl Into<String>) -> Result<Self> {
        Self::with_url(token, "https://api.karboai.com")
    }
    /// For another server, for example a local one in tests.
    pub fn with_url(token: impl Into<String>, base: &str) -> Result<Self> {
        let base = Url::parse(base).map_err(|_| VoiceError::BadAddress)?;
        let http = Client::builder().timeout(Duration::from_secs(20)).build()?;
        Ok(Self { http, base, token: token.into() })
    }

    async fn call(&self, method: Method, chat_id: &str, action: &str) -> Result<reqwest::Response> {
        if matches!(chat_id, "" | "." | "..") {
            return Err(VoiceError::BadAddress);
        }
        let mut url = self.base.clone();
        url.path_segments_mut()
            .map_err(|()| VoiceError::BadAddress)?
            .pop_if_empty()
            .extend(["bot", "chat", chat_id, "voice", action]);
        let answer = self.http.request(method, url).header("Bot-Token", &self.token).send().await?;
        if answer.status().is_success() {
            return Ok(answer);
        }
        let status = answer.status().as_u16();
        let wait = answer.headers().get("Retry-After").and_then(|v| v.to_str().ok()?.parse().ok());
        let body = answer.text().await.unwrap_or_default();
        Err(VoiceError::refusal(status, body, wait.map(Duration::from_secs)))
    }
    async fn json<T: DeserializeOwned>(&self, method: Method, chat_id: &str, action: &str) -> Result<T> {
        Ok(self.call(method, chat_id, action).await?.json().await?)
    }

    /// Is there a voice chat, and who is in it?
    pub async fn status(&self, chat_id: &str) -> Result<Status> {
        self.json(Method::GET, chat_id, "status").await
    }

    /// Open a voice chat in `chat_id` and enter it. The bot has to be the organizer or a helper there.
    /// If a voice chat is open already, the bot just enters. `hear` is the sender of [`JoinOptions`].
    pub async fn start(&self, chat_id: &str, hear: Option<mpsc::Sender<Sound>>) -> Result<(Voice, mpsc::UnboundedReceiver<Event>)> {
        self.ask(chat_id, "start", JoinOptions { listen_only: false, hear }).await
    }

    /// Enter the open voice chat of `chat_id`. The events may be dropped if you do not need them.
    pub async fn join(&self, chat_id: &str, options: JoinOptions) -> Result<(Voice, mpsc::UnboundedReceiver<Event>)> {
        let action = if options.listen_only { "listen" } else { "join" };
        self.ask(chat_id, action, options).await
    }

    async fn ask(&self, chat_id: &str, action: &str, options: JoinOptions) -> Result<(Voice, mpsc::UnboundedReceiver<Event>)> {
        let ticket: Ticket = self.json(Method::POST, chat_id, action).await?;
        match self.enter(chat_id, ticket, options).await {
            Ok(entered) => Ok(entered),
            Err(error) => {
                let _ = self.call(Method::POST, chat_id, "leave").await;
                Err(error)
            }
        }
    }

    async fn enter(&self, chat_id: &str, ticket: Ticket, options: JoinOptions) -> Result<(Voice, mpsc::UnboundedReceiver<Event>)> {
        let slow = |_| VoiceError::Room("it took too long".into());
        let failed = |e: RoomError| VoiceError::Room(e.to_string());
        let mut room_options = RoomOptions::default();
        room_options.auto_subscribe = options.hear.is_some();
        let entering = Room::connect(&ticket.url, &ticket.voice_token, room_options);
        let (room, happened) = timeout(Duration::from_secs(20), entering).await.map_err(slow)?.map_err(failed)?;

        let mut microphone = None;
        if !options.listen_only {
            // A short queue, so that pause and stop are heard at once.
            let source = NativeAudioSource::new(AudioSourceOptions::default(), RATE, 1, 200);
            let track = LocalAudioTrack::create_audio_track("bot", RtcAudioSource::Native(source.clone()));
            let mut publish = TrackPublishOptions::default();
            publish.source = TrackSource::Microphone;
            publish.dtx = false;
            let me = room.local_participant();
            let publishing = me.publish_track(LocalTrack::Audio(track.clone()), publish);
            timeout(Duration::from_secs(15), publishing).await.map_err(slow)?.map_err(failed)?;
            microphone = Some((source, track));
        }

        let (tell, events) = mpsc::unbounded_channel();
        let control = Arc::new(watch::Sender::new(Control { volume: 1.0, paused: false, stopped: false }));
        let watcher = tokio::spawn(watch_room(happened, tell, options.hear, control.clone()));
        let voice = Voice {
            api: self.clone(),
            chat_id: chat_id.into(),
            room,
            microphone,
            control,
            playing: Mutex::new(None),
            watcher,
        };
        Ok((voice, events))
    }
}

async fn watch_room(
    mut happened: mpsc::UnboundedReceiver<RoomEvent>,
    tell: mpsc::UnboundedSender<Event>,
    hear: Option<mpsc::Sender<Sound>>,
    control: Arc<watch::Sender<Control>>,
) {
    let mut ears = HashMap::new();
    while let Some(event) = happened.recv().await {
        match event {
            RoomEvent::ParticipantConnected(p) => drop(tell.send(Event::Joined(p.identity().to_string()))),
            RoomEvent::ParticipantDisconnected(p) => drop(tell.send(Event::Left(p.identity().to_string()))),
            RoomEvent::TrackSubscribed { track: RemoteTrack::Audio(track), participant, .. } => {
                let Some(hear) = hear.clone() else { continue };
                let user_id = participant.identity().to_string();
                let stream = NativeAudioStream::new(track.rtc_track(), RATE as i32, 1);
                ears.insert(track.sid(), Ear(tokio::spawn(listen(stream, user_id, hear))));
            }
            RoomEvent::TrackUnsubscribed { track, .. } => drop(ears.remove(&track.sid())),
            RoomEvent::Disconnected { reason } => {
                control.send_modify(|c| c.stopped = true);
                let _ = tell.send(Event::Closed(format!("{reason:?}")));
                return;
            }
            _ => {}
        }
    }
}

/// Stops listening to one person when dropped.
struct Ear(JoinHandle<()>);
impl Drop for Ear {
    fn drop(&mut self) {
        self.0.abort();
    }
}
async fn listen(mut stream: NativeAudioStream, user_id: String, hear: mpsc::Sender<Sound>) {
    while let Some(frame) = stream.next().await {
        let sound = Sound { user_id: user_id.clone(), pcm: frame.data.into_owned() };
        if let Err(mpsc::error::TrySendError::Closed(_)) = hear.try_send(sound) {
            return;
        }
    }
}

#[derive(Clone, Copy)]
struct Control {
    volume: f32,
    paused: bool,
    stopped: bool,
}

/// A voice chat the bot is in. Made by [`KarboVoice::start`] or [`KarboVoice::join`].
pub struct Voice {
    api: KarboVoice,
    chat_id: String,
    room: Room,
    microphone: Option<(NativeAudioSource, LocalAudioTrack)>,
    control: Arc<watch::Sender<Control>>,
    playing: Mutex<Option<JoinHandle<Result<bool>>>>,
    watcher: JoinHandle<()>,
}

impl Voice {
    pub fn is_connected(&self) -> bool {
        self.room.connection_state() != ConnectionState::Disconnected
    }
    /// The ids of everyone else in the voice chat.
    pub fn members(&self) -> Vec<String> {
        self.room.remote_participants().keys().map(|id| id.to_string()).collect()
    }

    /// Play an audio file from this computer, in place of what is playing. Returns when it starts.
    pub async fn play(&self, file: impl AsRef<Path>) -> Result<()> {
        let (source, _) = self.microphone.as_ref().ok_or(VoiceError::ListenerOnly)?;
        let mut playing = self.playing.lock().await;
        self.halt(&mut playing).await;
        if !self.is_connected() {
            return Err(VoiceError::NotConnected);
        }
        if !file.as_ref().is_file() {
            return Err(VoiceError::BadFile);
        }
        let mut input = OsString::from("file:");
        input.push(file.as_ref());
        let decoder = Command::new("ffmpeg")
            .args(["-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe", "-i"])
            .arg(input)
            .args(["-vn", "-ac", "1", "-ar", "48000", "-f", "s16le", "pipe:1"])
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .kill_on_drop(true)
            .spawn()
            .map_err(VoiceError::Ffmpeg)?;
        self.control.send_modify(|c| (c.paused, c.stopped) = (false, false));
        *playing = Some(tokio::spawn(feed(decoder, source.clone(), self.control.subscribe())));
        Ok(())
    }
    /// Wait for the end. `true`: it played to the end. `false`: stopped, or nothing was playing.
    pub async fn wait(&self) -> Result<bool> {
        loop {
            {
                let mut playing = self.playing.lock().await;
                match playing.as_ref() {
                    None => return Ok(false),
                    Some(task) if task.is_finished() => {
                        return playing.take().unwrap().await.unwrap_or(Ok(false));
                    }
                    Some(_) => {}
                }
            }
            tokio::time::sleep(Duration::from_millis(20)).await;
        }
    }
    pub fn pause(&self) {
        self.control.send_modify(|c| c.paused = true);
    }
    pub fn resume(&self) {
        self.control.send_modify(|c| c.paused = false);
    }
    pub async fn stop(&self) {
        self.halt(&mut *self.playing.lock().await).await;
    }
    async fn halt(&self, playing: &mut Option<JoinHandle<Result<bool>>>) {
        if let Some(task) = playing.take() {
            self.control.send_modify(|c| c.stopped = true);
            let _ = task.await;
        }
    }
    /// 0 to 100.
    pub fn set_volume(&self, percent: u8) {
        self.control.send_modify(|c| c.volume = f32::from(percent.min(100)) / 100.0);
    }
    /// Close the microphone. Everyone sees the bot as muted, and the file goes on in silence.
    pub fn mute(&self) {
        if let Some((_, track)) = &self.microphone {
            track.mute();
        }
    }
    pub fn unmute(&self) {
        if let Some((_, track)) = &self.microphone {
            track.unmute();
        }
    }
    /// Close the voice chat for everyone. The bot has to be the organizer or a helper.
    pub async fn end(&self) -> Result<()> {
        self.api.call(Method::POST, &self.chat_id, "end").await?;
        self.leave().await
    }
    /// Leave the voice chat. Safe to call twice.
    pub async fn leave(&self) -> Result<()> {
        self.stop().await;
        self.watcher.abort();
        let _ = timeout(Duration::from_secs(5), self.room.close()).await;
        self.api.call(Method::POST, &self.chat_id, "leave").await.map(drop)
    }
}
impl Drop for Voice {
    fn drop(&mut self) {
        self.control.send_modify(|c| c.stopped = true);
        self.watcher.abort();
    }
}

async fn feed(mut decoder: Child, source: NativeAudioSource, mut control: watch::Receiver<Control>) -> Result<bool> {
    let mut out = decoder.stdout.take().expect("piped");
    let (mut bytes, mut gain, mut any) = ([0u8; FRAME * 2], 0f32, false);
    loop {
        let mut n = 0;
        while n < bytes.len() {
            match out.read(&mut bytes[n..]).await {
                Ok(more) if more > 0 => n += more,
                _ => break,
            }
        }
        if n < 2 {
            if !any {
                return Err(VoiceError::BadFile);
            }
            source_empties().await;
            return Ok(!control.borrow().stopped);
        }
        any = true;
        let now = *control.borrow_and_update();
        if now.stopped && gain == 0.0 {
            return Ok(false);
        }
        // Glide to the new loudness within the frame: a jump is heard as a click.
        let want = if now.paused || now.stopped { 0.0 } else { now.volume };
        let count = n / 2;
        let step = (want - gain) / count as f32;
        let pcm: Vec<i16> = bytes[..count * 2]
            .chunks_exact(2)
            .enumerate()
            .map(|(i, b)| (f32::from(i16::from_le_bytes([b[0], b[1]])) * (gain + step * i as f32)) as i16)
            .collect();
        gain = want;
        // Waits while the queue is full, which keeps the file at its own speed.
        let frame = AudioFrame { data: pcm.into(), sample_rate: RATE, num_channels: 1, samples_per_channel: count as u32 };
        if source.capture_frame(&frame).await.is_err() || now.stopped {
            return Ok(false);
        }
        if now.paused && control.wait_for(|c| !c.paused || c.stopped).await.is_err() {
            return Ok(false);
        }
    }
}
/// Lets the queue, 200 ms at most, play out.
async fn source_empties() {
    tokio::time::sleep(Duration::from_millis(200)).await;
}

#[test]
fn every_refusal_has_its_name() {
    let of = |status, body: &str| VoiceError::refusal(status, body.into(), Some(Duration::from_secs(7)));
    assert!(matches!(of(409, r#"{"error":"already_in_realtime"}"#), VoiceError::BusyElsewhere));
    assert!(matches!(of(503, r#"{"error":"voice_unavailable"}"#), VoiceError::Unavailable));
    assert!(matches!(of(429, "slow down"), VoiceError::RateLimited { retry_after: Some(d) } if d.as_secs() == 7));
    assert!(matches!(of(502, "<html>"), VoiceError::Refused { status: 502, .. }));
}
