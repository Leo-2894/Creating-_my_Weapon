// 시청 화면. 소식을 받아 그리기만 한다. 방송의 상태는 서버에만 있다.
import { floorOf } from './core/image.mjs';
import { createLink } from './core/link.mjs';
import { createPlayer } from './core/player.mjs';
import { createPerformer } from './core/performer.mjs';
import { createScene } from './core/scene.mjs';

const $ = (id) => document.getElementById(id);
const won = (n) => `${n.toLocaleString('ko-KR')}원`;
const el = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined) e.textContent = text; if (cls) e.className = cls; return e; };

let show = null; // 서버가 보낸 방송의 모습
let say = null; // 지금 한마디
let before = null; // 앞의 한마디. 다음 말이 시작될 때까지 그 자세로 있는다
let picked = null; // 손님이 고른 상품. 없으면 진행자가 말하는 상품
let shot = null; // 보고 있는 사진. -1이면 3D
let table = null; // 3D 자리 { url, view }. 만들지 못하면 view가 null
let muted = false;
let me = null; // 나에게만 온 것: 다시 보낼 수 있는 시각과 내 질문의 순서
let asking = false; // 입력칸이 질문 쓰기인가
const started = (window.__started = []); // 소리를 내기 시작한 서버 시각. 화면끼리 견줄 때 본다

const link = createLink(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws`, hear);
const player = createPlayer(link.now, { log: (x) => started.push({ ...x, wall: Date.now() + x.at - link.now() }) });
const performer = (window.__performer = createPerformer($('character')));
const paint = createScene((url, clear) => {
  $('scene').style.backgroundImage = url ? `url("${url}")` : '';
  document.documentElement.classList.toggle('clear', clear);
});
const product = () => show?.products.find((p) => p.id === (picked ?? say?.product)) ?? show?.products[0];

function hear(m) {
  if (m.t === 'state') {
    show = m;
    [say, before] = [m.current, null];
    drawState();
    $('chats').replaceChildren();
    m.chats.forEach(addChat);
    if (say && !muted) player.play(say); else player.stop();
  } else if (m.t === 'say') {
    if (say?.product !== m.product) shot = null;
    [say, before] = [m, say];
    setTimeout(() => { if (say === m && table?.url === product()?.model) table?.view?.show(m.view); }, Math.max(0, m.at - link.now()));
    if (!muted) player.play(m);
    drawGoods();
  } else if (m.t === 'stage') paint(m.stage);
  else if (m.t === 'chat') addChat(m);
  else if (m.t === 'sale') {
    show.products.find((p) => p.id === m.product).stock = m.stock;
    addLine('🎉', `${m.nick}님이 ${m.name} ${m.qty}개를 샀어요`, 'sale');
    toast(`${m.nick}님 구매! ${m.name} ${m.qty}개`);
    drawGoods();
  } else if (m.t === 'me') {
    me = m;
    $('mine').textContent = m.waiting.map((w) => (w.ahead ? `내 질문 앞에 ${w.ahead}개` : '다음이 내 질문 차례예요')).join(' · ');
    if (m.took) { $('text').value = ''; $('no').textContent = ''; askMode(false); } // 서버가 받은 뒤에 지운다. 거절되면 고쳐서 다시 보낼 수 있다
  } else if (m.t === 'plan') show.asks_until = m.asks_until;
  else if (m.t === 'no') $('no').textContent = m.why;
  else if (m.t === 'closed') $('status').textContent = '다시 잇는 중…';
  else if (m.t === 'open') $('status').textContent = '';
}

function addLine(who, text, cls) {
  const list = $('chats');
  const low = list.scrollHeight - list.scrollTop - list.clientHeight < 60;
  const li = el('li', undefined, cls);
  li.append(el('b', who), text);
  list.append(li);
  while (list.children.length > 200) list.firstChild.remove();
  if (low) list.scrollTop = list.scrollHeight;
}
const addChat = (m) => addLine(m.nick, m.text, m.ask && 'ask');

let toastTimer;
function toast(text) {
  $('toast').textContent = text;
  $('toast').hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $('toast').hidden = true; }, 3500);
}

function drawState() {
  const { state, card, products } = show;
  $('title').textContent = card && products.length ? `${card}의 라이브: ${products.map((p) => p.name).join(', ')}` : '방송 준비 중';
  performer.set(show.character);
  paint(show.stage);
  const text = { draft: '방송을 준비하고 있어요. 이 화면을 열어 두면 시작할 때 바로 보여요.', live: '방송 중이에요!', paused: '잠깐 쉬는 중이에요. 곧 돌아올게요.', ended: '방송이 끝났어요. 함께해 주셔서 고마워요!' }[state];
  $('coverText').textContent = text;
  $('enter').hidden = player.unlocked || state === 'ended';
  $('cover').hidden = state === 'live' && player.unlocked;
  $('mute').hidden = !player.unlocked;
  $('end').hidden = state !== 'ended';
  if (state !== 'live' && state !== 'paused') { $('mine').textContent = ''; askMode(false); }
  if (state === 'ended') {
    const { sold, unanswered } = show.summary;
    $('sold').replaceChildren(...(sold.length ? sold.map((s) => el('li', `${s.name} ${s.qty}개, ${won(s.won)}`)) : [el('li', '없음')]));
    $('unanswered').replaceChildren(...(unanswered.length ? unanswered.map((q) => el('li', q)) : [el('li', '없음')]));
  }
  drawGoods();
}

function drawGoods() {
  const p = product();
  if (!p) return;
  const live = show.state === 'live';
  $('name').textContent = p.name;
  $('demo').hidden = !p.demo;
  $('price').textContent = won(p.price);
  $('stock').textContent = p.stock ? `남은 수량 ${p.stock}개` : '다 팔렸어요';
  $('buy').disabled = !live || !p.stock;
  const flat = !p.model || (table?.url === p.model && table.view === null); // 3D가 없거나 이 기기에서 안 된다
  if (flat && shot === -1) shot = null;
  shot ??= flat ? 0 : -1;
  drawTable(shot === -1 ? p : null);
  const src = shot === -1 ? null : p.photos[shot] ?? p.photos[0];
  $('item').hidden = !src;
  if (src && !$('photo').src.endsWith(src)) $('photo').src = src;
  $('photo').alt = `${p.name} 사진`;
  $('photo').classList.toggle('show', live && say?.moves.flat.some((s) => s.pose === 'show'));
  $('thumbs').replaceChildren(...(p.photos.length + !flat > 1 ? [...(flat ? [] : [null]), ...p.photos].map((u, n) => {
    const i = flat ? n : n - 1;
    const b = el('button', u ? undefined : '3D');
    b.setAttribute('aria-pressed', i === shot);
    if (u) { b.setAttribute('aria-label', `사진 ${i + 1}`); b.append(Object.assign(new Image(), { src: u, alt: '' })); }
    b.onclick = () => { shot = i; tapped(p.id); drawGoods(); };
    return b;
  }) : []));
  $('tabs').replaceChildren(...(show.products.length > 1 ? show.products.map((x) => {
    const b = el('button', x.name);
    b.setAttribute('aria-pressed', x === p);
    b.onclick = () => { picked = picked === x.id ? null : x.id; shot = null; if (picked) tapped(x.id); drawGoods(); };
    return b;
  }) : []));
}

// 그림자를 상품이 바닥에 닿은 곳에 둔다
$('photo').onload = () => {
  const c = new OffscreenCanvas(100, Math.max(1, Math.round((100 * $('photo').naturalHeight) / $('photo').naturalWidth)));
  const g = c.getContext('2d');
  g.drawImage($('photo'), 0, 0, c.width, c.height);
  $('item').style.setProperty('--lift', floorOf(g.getImageData(0, 0, c.width, c.height).data, c.width, c.height));
};

// 상품을 눌러 보거나 돌려 봤다고 알린다. 사람 수는 서버가 화면마다 한 명으로 센다.
const tapped = (id) => { if (show.state === 'live') link.send({ t: 'tap', product: id }); };
$('photo').onclick = () => { const p = product(); if (p) tapped(p.id); };

// 3D 상품을 보인다. 이 기기에서 안 되면 사진으로 돌아간다.
async function drawTable(p) {
  $('table').hidden = !p;
  if (!p || table?.url === p.model) return;
  table?.view?.dispose();
  const mine = (table = { url: p.model, view: undefined });
  try {
    const { createTurntable } = await import('./core/turntable.mjs');
    if (table !== mine) return;
    const view = await createTurntable($('table'), p.model, { onSpin: () => tapped(p.id) });
    if (table !== mine) view.dispose(); else { mine.view = view; window.__table = view; }
  } catch {
    if (table !== mine) return;
    mine.view = null;
    drawGoods();
  }
}

$('enter').onclick = async () => {
  await player.unlock();
  if (show) drawState();
  if (say) player.play(say);
};
$('mute').onclick = () => {
  muted = !muted;
  $('mute').textContent = muted ? '소리 켜기' : '소리 끄기';
  if (muted) player.stop(); else if (say) player.play(say);
};
try { $('nick').value = localStorage.getItem('ailive-nick') ?? ''; } catch { /* 저장을 막은 브라우저 */ }
const nick = () => {
  const name = $('nick').value.trim() || '손님';
  try { localStorage.setItem('ailive-nick', name); } catch { /* 저장을 막은 브라우저 */ }
  return name;
};
$('form').onsubmit = (e) => {
  e.preventDefault();
  $('no').textContent = show?.state === 'live' ? '' : '방송 중에만 채팅할 수 있어요.';
  if (!$('text').value.trim() || show?.state !== 'live' || (!asking && $('send').disabled)) return;
  link.send({ t: asking ? 'ask' : 'chat', nick: nick(), text: $('text').value });
};
function askMode(on) {
  if (asking === on) return;
  asking = on;
  $('form').classList.toggle('asking', on);
  $('text').placeholder = on ? '진행자에게 물어볼 것을 적으세요' : '하고 싶은 말을 적으세요';
  $('text').setAttribute('aria-label', on ? '질문' : '채팅');
}
$('ask').onclick = () => { askMode(!asking); $('no').textContent = ''; $('text').focus(); };

// 남은 시간을 버튼에 숫자로 보인다. 제한은 서버가 지키고, 여기서는 보이기만 한다.
function drawButtons(now) {
  const left = (kind) => Math.max(0, Math.ceil(((me?.[`${kind}_at`] ?? 0) - now) / 1000));
  const over = show?.state === 'live' && now >= show.asks_until;
  if (over && asking) askMode(false);
  const put = (id, text, off) => { const b = $(id); if (b.textContent !== text) b.textContent = text; if (b.disabled !== off) b.disabled = off; };
  put('ask', asking ? '취소' : over ? '질문 마감' : left('ask') ? `질문 ${left('ask')}초` : '질문하기', !asking && (over || left('ask') > 0));
  const wait = asking ? 0 : left('chat');
  put('send', asking ? '질문 보내기' : wait ? `보내기 ${wait}초` : '보내기', wait > 0);
}
$('buy').onclick = () => { $('no').textContent = link.send({ t: 'buy', nick: nick(), product: product().id, qty: Number($('qty').value) }) ? '' : '방송에 다시 잇는 중이에요. 잠시 뒤에 다시 눌러 주세요.'; };

(function frame() {
  const now = link.now();
  performer.draw(before && now < say.at ? before : say, now);
  const on = say && show?.state === 'live' && now >= say.at - 50;
  const text = on ? say.text : '';
  if ($('caption').textContent !== text && (on || !say)) $('caption').textContent = text;
  const card = on && now < say.at + say.ms ? say.ask : null; // 답이 끝나면 내린다
  if ($('asked').hidden !== !card) $('asked').hidden = !card;
  if (card) {
    const who = `${card.who}의 질문`;
    if ($('askedWho').textContent !== who) $('askedWho').textContent = who;
    if ($('askedText').textContent !== card.text) $('askedText').textContent = card.text;
  }
  drawButtons(now);
  requestAnimationFrame(frame);
})();
