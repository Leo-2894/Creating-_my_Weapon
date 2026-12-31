// 발표용 창(word_mute/page.mjs)의 사본에 분류기의 답과 세는 단추를 더한 것이다.
import { PLAIN, Sound } from './rules.mjs';

const $ = (id) => document.getElementById(id);
const PICTURE = `<svg viewBox="0 0 1600 900" preserveAspectRatio="xMidYMid slice" role="img" aria-label="카메라 대신 보여 주는 그림">
  <rect width="1600" height="900" fill="#e2d8f7"/><rect y="640" width="1600" height="260" fill="#b9a3e8"/>
  <circle cx="800" cy="330" r="130" fill="#ffe0c7"/><path d="M670 320a130 130 0 0 1 260 0q-130-70-260 0z" fill="#4a2f2a"/>
  <path d="M560 760q0-270 240-270t240 270z" fill="#5b36ad"/><rect x="1080" y="520" width="190" height="190" rx="20" fill="#ff682f"/>
  <circle cx="760" cy="345" r="10"/><circle cx="840" cy="345" r="10"/><path d="M765 390q35 30 70 0" fill="none" stroke="#271a32" stroke-width="8"/></svg>`;
for (const box of document.querySelectorAll('.picture')) box.innerHTML = PICTURE;
$('bars').innerHTML = '<i></i>'.repeat(16);

/** 이 PC의 서버에 묻는다. 1초 안에 답이 없으면 null이다. */
const post = (path, lines, chat = false) => fetch(path, {
  method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ lines, chat }), signal: AbortSignal.timeout(1000),
}).then((r) => (r.ok ? r.json() : null), () => null);
const TROUBLE = {
  look: '분류기가 답하지 않아요. 지금은 목록에 있는 욕설만 걸어요.',
  list: '창의 프로그램이 답하지 않아요. 아무 말도 걸지 못해요. 창을 다시 열어 주세요.',
};

const sound = new Sound(draw, {
  list: (lines) => post('/list', lines),
  look: async (lines, chat) => (await post('/look', lines, chat))?.seen ?? null,
});
let gate; // 시청자에게 나가는 소리. 마이크는 끄지 않는다
let speaker;
let meter;
let context;
let mic;
let camera;
let socket;
let trouble = '';
let state = '시작을 누르면 마이크와 카메라를 켜요';

const plain = (kinds) => kinds.map((kind) => PLAIN[kind]).join(', ');

function draw() {
  const { off, words, soft, lines, note, tally } = sound;
  if (gate) gate.gain.value = off ? 0 : 1;
  $('host').classList.toggle('off', off);
  $('viewer').classList.toggle('off', off);
  $('warning').hidden = !off;
  $('lines').hidden = off;
  $('word').textContent = plain(words);
  $('care').hidden = !soft.length;
  $('care').textContent = `조심해 주세요: ${plain(soft)}`;
  $('blind').hidden = !sound.trouble;
  $('blind').textContent = TROUBLE[sound.trouble] ?? '';
  $('tally').textContent = `${tally.lines}줄 · 잘못 걸었어요 ${tally.wrong} · 놓쳤어요 ${tally.missed}`;
  $('last').replaceChildren(...(lines.length ? row(lines.at(-1)).childNodes : []));
  $('lines').replaceChildren(...(lines.length ? lines.map(row) : [Object.assign(document.createElement('p'), { textContent: '받아 적은 말이 여기에 나와요' })]));
  $('back').hidden = !note;
  $('back').textContent = note?.host ?? '';
  $('notice').hidden = !off && !note?.viewer;
  $('notice').className = `over ${off ? 'bad' : 'good'}`;
  $('notice').textContent = off ? '쇼호스트가 방금 한 말을 바로잡고 있어요. 잠시 소리가 나오지 않아요' : (note?.viewer ?? '');
  $('sound').textContent = off ? '🔇 소리 꺼짐' : '🔊 소리 켜짐';
}

/** 말 한 줄. 소리를 끈 줄은 빨갛게, 경고만 한 줄은 노랗게, 그 밑에 가장 높은 묶음과 점수, 걸린 시간을 적는다. */
function row(line) {
  const p = document.createElement('p');
  const said = Object.assign(document.createElement(line.kinds.length ? 'mark' : 'span'), { textContent: line.text });
  said.classList.toggle('soft', !line.loud);
  const told = document.createElement('small');
  told.textContent = [
    line.typed && '직접 친 글',
    line.state === 'wait' && '보는 중',
    line.state === 'missed' && '못 봄',
    line.held && '확인 중',
    line.kinds.length && `${line.loud ? '걸림' : '주의'}: ${plain(line.kinds)}`,
    line.top && `가장 높은 것 ${line.top[0]} ${line.top[1].toFixed(2)}`,
    line.ms !== null && `${Math.round(line.ms)}ms`,
  ].filter(Boolean).join(' · ');
  told.classList.toggle('missed', line.state === 'missed');
  p.append(said, told);
  if (line.state !== 'wait') {
    const button = Object.assign(document.createElement('button'), { type: 'button', textContent: line.kinds.length ? '잘못 걸었어요' : '놓쳤어요' });
    button.setAttribute('aria-pressed', line.marked);
    button.onclick = () => sound.mark(line);
    p.append(button);
  }
  return p;
}

function tell() {
  $('trouble').hidden = !trouble;
  $('trouble').textContent = trouble;
  $('state').textContent = state;
  $('listen').textContent = socket ? '멈추기' : mic ? '다시 듣기' : '시작';
}

const clock = (s) => `${Math.floor(s / 60)}분 ${Math.floor(s % 60)}초`;
function showUsed({ used, limit, rate }) {
  $('used').textContent = `받아쓰기 ${clock(used)} 씀(약 ${(used * rate).toFixed(2)}달러) / ${clock(limit)}`;
}

/** 소리가 지나가는 길: 마이크 → 문(gate) → 막대 → 스피커. 받아쓰기는 문 앞의 소리를 듣는다. */
async function openSound() {
  context = new AudioContext();
  gate = context.createGain();
  meter = context.createAnalyser();
  meter.fftSize = 1024;
  meter.smoothingTimeConstant = 0;
  speaker = context.createGain();
  speaker.gain.value = hearing() ? 1 : 0;
  gate.connect(meter).connect(speaker).connect(context.destination);
  draw();
  try {
    mic = await navigator.mediaDevices.getUserMedia({ audio: true });
    context.createMediaStreamSource(mic).connect(gate);
    for (const track of mic.getTracks()) {
      track.onended = () => {
        socket?.close();
        ended('마이크가 빠졌어요. 다시 꽂고 창을 새로고침해 주세요.');
      };
    }
  } catch {
    // 막대와 꺼지는 소리는 보여 줄 수 있게 시험 소리를 넣는다.
    const [tone, wave, depth] = [context.createOscillator(), context.createOscillator(), context.createGain()];
    const level = context.createGain();
    tone.frequency.value = 330;
    wave.frequency.value = 1.5;
    level.gain.value = 0.15;
    depth.gain.value = 0.1;
    wave.connect(depth).connect(level.gain);
    tone.connect(level).connect(gate);
    tone.start();
    wave.start();
  }
  await context.resume();
}

async function openCamera() {
  try {
    camera = await navigator.mediaDevices.getUserMedia({ video: { width: 1280, height: 720 } });
  } catch {
    return; // 그림이 그대로 보인다
  }
  for (const id of ['mine', 'theirs']) $(id).srcObject = camera;
  const picture = (hidden) => document.querySelectorAll('.picture').forEach((box) => (box.hidden = hidden));
  picture(true);
  camera.getTracks()[0].onended = () => picture(false);
}

function ended(why) {
  socket = undefined;
  if (why) trouble = `${why} 직접 쳐서 넣기는 계속 돼요.`;
  state = '받아쓰기 멈춤';
  sound.listening(false);
  tell();
}

/** 마이크 소리를 0.1초씩 이 PC의 서버로 보낸다. 저절로 다시 잇지 않는다. */
async function listen() {
  const ear = new AudioContext({ sampleRate: 16_000 });
  const mine = new WebSocket(`ws://${location.host}/listen`);
  mine.binaryType = 'arraybuffer';
  socket = mine;
  trouble = '';
  state = '받아쓰기를 잇는 중이에요';
  tell();
  let startedAt = 0;
  mine.onmessage = async ({ data }) => {
    if (socket !== mine) return;
    const told = JSON.parse(data);
    if (told.used !== undefined) showUsed(told);
    if (told.type === 'line') sound.hear(told.text, { at: startedAt + told.at * 1000 });
    if (told.type === 'end') ended(told.why);
    if (told.type !== 'ready') return;
    await ear.audioWorklet.addModule('/worklet.js');
    if (socket !== mine) return; // 그사이 멈추기를 눌렀다
    const pieces = new AudioWorkletNode(ear, 'pieces', { channelCount: 1, channelCountMode: 'explicit' });
    startedAt = performance.now();
    pieces.port.onmessage = ({ data: piece }) => mine.readyState === WebSocket.OPEN && mine.send(piece);
    ear.createMediaStreamSource(mic).connect(pieces).connect(ear.destination);
    await ear.resume();
    state = '듣고 있어요';
    sound.listening(true);
    tell();
  };
  mine.onclose = () => {
    ear.close();
    fetch('/used').then((r) => r.json()).then(showUsed, () => {});
    if (socket === mine) ended('받아쓰기 연결이 끊겼어요.');
  };
}

$('listen').onclick = async () => {
  if (socket) {
    socket.close();
    return ended('');
  }
  $('listen').disabled = true;
  if (!context) await Promise.all([openSound(), openCamera()]);
  $('listen').disabled = false;
  if (mic) return listen();
  trouble = '마이크를 켜지 못해 시험 소리로 보여 줘요. 마이크를 허락했으면 새로고침해 주세요. 직접 쳐서 넣기는 계속 돼요.';
  state = '마이크 없음';
  tell();
};
$('again').onclick = () => {
  sound.startOver();
  $('typed').value = '';
  trouble = socket || mic || !context ? '' : trouble;
  tell();
};
$('wrong').onclick = () => sound.release('host');
const hearing = () => $('ear').getAttribute('aria-pressed') === 'true';
$('ear').onclick = () => {
  const on = !hearing();
  $('ear').setAttribute('aria-pressed', on);
  $('ear').textContent = on ? '시청자 소리 듣는 중 (끄기)' : '시청자 소리 듣기';
  if (speaker) speaker.gain.value = on ? 1 : 0;
};
const chatting = () => $('kind').value === 'chat';
document.querySelector('form').onsubmit = (event) => {
  event.preventDefault();
  const text = $('typed').value.trim();
  $('typed').value = '';
  if (text) sound.hear(text, { typed: true, chat: chatting() });
};
// 여러 줄을 붙여 넣으면 줄마다 하나씩 넣는다
$('typed').onpaste = (event) => {
  const lines = event.clipboardData.getData('text').split(/\r?\n/);
  if (lines.length < 2) return;
  event.preventDefault();
  lines[0] = $('typed').value + lines[0];
  $('typed').value = '';
  sound.hearAll(lines.map((text) => text.trim()).filter(Boolean), chatting());
};

/** 시청자에게 나가는 소리의 크기(0~1). 막대와 확인할 때 쓴다. */
export function level() {
  if (!meter) return 0;
  const wave = new Float32Array(meter.fftSize);
  meter.getFloatTimeDomainData(wave);
  return Math.sqrt(wave.reduce((sum, v) => sum + v * v, 0) / wave.length);
}
const bars = [...$('bars').children];
setInterval(() => {
  const now = Math.min(1, level() * 5);
  bars.forEach((bar, i) => {
    const height = bar.nextSibling ? parseFloat(bars[i + 1].style.height || 0) : now * 100;
    bar.style.height = sound.off ? '0' : `${height}%`;
  });
}, 80);

tell();
draw();
fetch('/used').then((r) => r.json()).then(showUsed, () => {});
