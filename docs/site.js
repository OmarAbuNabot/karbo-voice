{
const $ = id => document.getElementById(id), B = document.body, all = q => [...document.querySelectorAll(q)];
const ru = () => B.classList.contains('ru');

// Language
const langs = all('.lang button');
langs.forEach(b => b.onclick = () => {
  B.classList.toggle('ru', b.dataset.set === 'ru');
  document.documentElement.lang = b.dataset.set;
  langs.forEach(x => x.setAttribute('aria-pressed', x === b));
  draw();
});

// The docs: the same file that can go into Karbo's own page
fetch('voice-section.html').then(r => r.ok ? r.text() : Promise.reject()).then(text => {
  const page = new DOMParser().parseFromString(text, 'text/html');
  $('nav').append(...page.querySelectorAll('.nav-link'));
  page.querySelectorAll('pre').forEach(pre => {
    const box = document.createElement('div'), copy = document.createElement('button');
    box.className = 'code'; copy.className = 'copy'; copy.type = 'button';
    copy.innerHTML = '<span data-lang="en">Copy</span><span data-lang="ru">Копировать</span>';
    pre.replaceWith(box); box.append(pre, copy);
  });
  $('docs').append(page.querySelector('#voice'));
  all('.copy').forEach(b => {
    const was = b.innerHTML;
    b.onclick = async () => {
      try { await navigator.clipboard.writeText(b.previousElementSibling.textContent); b.textContent = ru() ? 'Готово' : 'Copied'; }
      catch { b.textContent = ru() ? 'Не вышло' : 'Select it'; }
      setTimeout(() => b.innerHTML = was, 1400);
    };
  });
  const cards = all('.endpoint-card'), links = all('.nav-link');
  const mark = () => {
    let on = '';
    for (const c of cards) if (c.getBoundingClientRect().top < 200) on = '#' + c.id;
    links.forEach(a => a.classList.toggle('on', a.getAttribute('href') === on));
  };
  addEventListener('scroll', mark, { passive: true }); mark();
  if (location.hash.length > 1) document.getElementById(location.hash.slice(1))?.scrollIntoView();
}).catch(() => { $('docs').innerHTML = '<p>The docs did not load. <a href="voice-section.html">Open them here.</a></p>'; });

// The voice chat
const people = [['Mira', '#ff9d5c', 0], ['Bot', '#7fe0b4', 1], ['Leo', '#5cc4ff', 0], ['Ada', '#ff8fb8', 0]];
const face = (color, bot) => bot
  ? `<svg viewBox="0 0 100 100"><path d="M50 24V13" stroke="#0d2a1d" stroke-width="5" stroke-linecap="round"/><circle cx="50" cy="11" r="5" fill="#0d2a1d"/><rect x="20" y="25" width="60" height="50" rx="19" fill="#0d2a1d"/><circle cx="38" cy="47" r="6.5" fill="#7fe0b4"/><circle cx="62" cy="47" r="6.5" fill="#7fe0b4"/><path d="M39 61q11 8 22 0" stroke="#7fe0b4" stroke-width="4.5" fill="none" stroke-linecap="round"/></svg>`
  : `<svg viewBox="0 0 100 100"><circle cx="37" cy="45" r="5.5" fill="#2a1450"/><circle cx="63" cy="45" r="5.5" fill="#2a1450"/><path d="M34 60q16 15 32 0" stroke="#2a1450" stroke-width="5.5" fill="none" stroke-linecap="round"/></svg>`;
$('seats').innerHTML = people.map(([name, color, bot]) => `<div class="seat out ${bot ? 'bot' : ''}" id="p-${name}"><div class="face" style="--c:${color}">${face(color, bot)}${bot ? '<span class="off"><svg viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="2.4" stroke-linecap="round"><path d="M9 9V6a3 3 0 0 1 6 0v6M12 18v3M6 11a6 6 0 0 0 9 5M4 4l16 16"/></svg></span>' : ''}</div>${name}</div>`).join('');

const me = { in: false, playing: false, paused: false, muted: false, volume: 1, at: 0, from: 0, waits: [] };
let open = true, ctx, buffer, node, loud, mic, meter, back, lang = 'py', busy = Promise.resolve();
const LENGTH = 16;

// An own little tune, calculated here
async function sound() {
  if (ctx) return ctx.resume();
  ctx = new (window.AudioContext || window.webkitAudioContext)();
  const o = new OfflineAudioContext(1, LENGTH * 32000, 32000), beat = 0.25;
  const note = (n, t, d, v, type) => {
    const s = o.createOscillator(), g = o.createGain();
    s.type = type; s.frequency.value = 440 * 2 ** ((n - 69) / 12);
    g.gain.setValueAtTime(0, t); g.gain.linearRampToValueAtTime(v, t + 0.012); g.gain.exponentialRampToValueAtTime(0.001, t + d);
    s.connect(g).connect(o.destination); s.start(t); s.stop(t + d);
  };
  const chords = [[57, 60, 64, 69], [53, 57, 60, 65], [48, 55, 60, 64], [55, 59, 62, 67]], tune = [76, 0, 74, 72, 0, 72, 74, 0, 69, 0, 72, 74, 76, 0, 79, 0];
  for (let i = 0; i < LENGTH / beat - 4; i++) {
    const chord = chords[(i >> 3) % 4], t = i * beat;
    note(chord[[0, 2, 1, 3, 2, 1, 3, 2][i % 8]] + 12, t, 0.5, 0.11, 'triangle');
    if (i % 4 === 0) note(chord[0] - 12, t, 0.8, 0.3, 'sine');
    if (i >= 16 && tune[i % 16]) note(tune[i % 16], t, 0.65, 0.13, 'triangle');
  }
  buffer = await o.startRendering();
  loud = ctx.createGain(); mic = ctx.createGain(); meter = ctx.createAnalyser(); meter.fftSize = 512;
  loud.connect(mic).connect(meter).connect(ctx.destination);
  await ctx.resume();
}
const where = () => me.playing && !me.paused ? ctx.currentTime - me.from : me.at;
const quiet = () => { if (node) { node.onended = null; node.stop(); node = null; } };
const settle = result => me.waits.splice(0).forEach(tell => tell(result));
function run(at) {
  quiet();
  node = ctx.createBufferSource(); node.buffer = buffer; node.connect(loud);
  node.onended = () => { node = null; me.playing = false; me.at = 0; settle(true); draw(); };
  node.start(0, at); me.from = ctx.currentTime - at; me.paused = false; me.playing = true;
}
const halt = () => { quiet(); me.playing = me.paused = false; me.at = 0; settle(false); };
const gone = () => { halt(); me.in = me.muted = false; me.volume = 1; $('vol').value = 100; $('volout').value = 100; };
const enter = () => { me.in = open = true; clearTimeout(back); };
const need = () => { if (!me.in) throw 'NotConnected'; };

const acts = {
  async start() { enter(); },
  async play() { enter(); await sound(); halt(); run(0); },
  async pause() { need(); if (me.playing && !me.paused) { me.at = where(); quiet(); me.paused = true; } },
  async resume() { need(); if (me.paused) run(me.at); },
  async stop() { need(); halt(); },
  async mute() { need(); me.muted = true; },
  async unmute() { need(); me.muted = false; },
  async volume() { need(); me.volume = $('vol').value / 100; },
  async members() { need(); return people.filter(p => !p[2]).map(p => p[0]); },
  async leave() { if (me.in) gone(); },
  async end() { gone(); open = false; clearTimeout(back); },
};

const rows = [], esc = s => s.replace(/[&<]/g, c => ({ '&': '&amp;', '<': '&lt;' }[c]));
const first = { py: 'player = Player("YOUR_BOT_TOKEN")', rs: 'let player = Player::new("YOUR_BOT_TOKEN")?;' };
function line(cmd, value) {
  const more = cmd === 'play' ? ', "song.mp3"' : cmd === 'volume' ? ', ' + value : '';
  const call = `player.${cmd}(chat_id${more})`;
  return lang === 'py' ? `await ${call}` : `${call}.await?;`;
}
const say = v => Array.isArray(v) ? JSON.stringify(v) : lang === 'py' ? (v ? 'True' : 'False') : String(v);
function write() {
  $('log').innerHTML = `<div class="c">${esc(first[lang])}</div>` + rows.map(r => `<div>${esc(line(r.cmd, r.value))}</div>` +
    (r.error ? `<div class="e">${r.error}</div>` : r.waiting ? '<div class="c">...</div>' : r.back === undefined ? '' : `<div class="r">${esc(say(r.back))}</div>`)).join('');
  $('log').scrollTop = 1e6;
}
function press(cmd) {
  const row = { cmd, value: $('vol').value }, last = rows.at(-1);
  if (cmd === 'volume' && last?.cmd === 'volume') rows.pop();
  rows.push(row); if (rows.length > 60) rows.shift();
  busy = busy.then(async () => {
    try {
      if (cmd === 'wait') {
        need();
        if (!me.playing) row.back = false;
        else { row.waiting = true; new Promise(tell => me.waits.push(tell)).then(v => { row.waiting = false; row.back = v; write(); }); }
      } else row.back = await acts[cmd]();
    } catch (error) { row.error = typeof error === 'string' ? error : 'This browser cannot play sound'; }
    if (ctx) {
      loud.gain.setTargetAtTime(me.volume, ctx.currentTime, 0.02);
      mic.gain.setTargetAtTime(me.muted ? 0 : 1, ctx.currentTime, 0.01);
    }
    write(); draw();
  });
}

const words = {
  closed: ['The voice chat is closed. start or play opens it again.', 'Голосовой чат закрыт. start или play откроет его снова.'],
  out: ['The bot is not in the voice chat', 'Бота нет в голосовом чате'], here: ['The bot is in', 'Бот в чате'],
  playing: ['Playing song.mp3', 'Играет song.mp3'], paused: ['Paused', 'Пауза'], muted: ['Muted, the song goes on in silence', 'Микрофон выключен, песня идёт без звука'],
};
function draw() {
  const key = !open ? 'closed' : !me.in ? 'out' : me.paused ? 'paused' : me.muted ? (me.playing ? 'muted' : 'here') : me.playing ? 'playing' : 'here';
  $('state').textContent = words[key][+ru()];
  $('room').classList.toggle('empty', !open);
  people.forEach(([name, , bot]) => $('p-' + name).classList.toggle('out', bot ? !me.in : !open));
  $('p-Bot').classList.toggle('muted', me.muted);
  all('#keys button').forEach(b => b.classList.toggle('dim', !me.in && !['play', 'start', 'leave', 'end'].includes(b.dataset.do)));
}
all('#keys button').forEach(b => b.onclick = () => press(b.dataset.do));
$('vol').oninput = () => { $('volout').value = $('vol').value; };
$('vol').onchange = () => press('volume');
$('clear').onclick = () => { rows.length = 0; write(); };
const tabs = all('[data-code]');
tabs.forEach(b => b.onclick = () => { lang = b.dataset.code; tabs.forEach(x => x.setAttribute('aria-pressed', x === b)); write(); });

const wave = new Uint8Array(512);
let level = 0;
(function frame() {
  let now = 0;
  if (meter && me.playing && !me.paused) { meter.getByteTimeDomainData(wave); for (const v of wave) now = Math.max(now, Math.abs(v - 128) / 26); }
  level += (Math.min(1, now) - level) * 0.25;
  $('p-Bot').style.setProperty('--l', level.toFixed(3));
  $('time').style.width = (me.playing ? Math.min(100, where() / LENGTH * 100) : 0) + '%';
  requestAnimationFrame(frame);
})();
write(); draw();
}
