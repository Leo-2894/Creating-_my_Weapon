// 준비 화면. 진행자의 열쇠는 이 탭에만 두고, 주소에서는 바로 지운다.
import { createCharacter } from './core/character.mjs';
import { shrinkImage } from './core/image.mjs';
import { createLink } from './core/link.mjs';
import { pose } from './core/stage.mjs';

const $ = (id) => document.getElementById(id);
const el = (tag, props = {}, ...kids) => { const e = Object.assign(document.createElement(tag), props); e.append(...kids); return e; };
const size = (n) => (n < 1048576 ? `${Math.round(n / 1024)}KB` : `${(n / 1048576).toFixed(1)}MB`);
const EMPTY = () => ({ name: '', price: 0, stock: 10, info: '', photos: [], model: null, blanks: [] });

let key = new URLSearchParams(location.hash.slice(1)).get('key') ?? sessionStorage.getItem('ailive-key') ?? '';
history.replaceState(null, '', location.pathname);
let show = null; // 서버가 준 방송
let form = null; // 고치고 있는 준비 내용
let lines = null; // 고치고 있는 대본
let link = null;
const preview = createCharacter($('preview'));
let trying = null;

const alertUser = (text) => { $('alert').textContent = text ?? ''; $('alert').hidden = !text; };

async function api(method, path, body) {
  const raw = body instanceof Blob;
  const res = await fetch(`/api/host/${path}`, { method, headers: { 'X-Host-Key': key, ...(raw ? {} : { 'Content-Type': 'application/json' }) }, body: raw ? body : body && JSON.stringify(body) });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw Object.assign(new Error(typeof data.detail === 'string' ? data.detail : '요청이 올바르지 않습니다.'), { status: res.status });
  return data;
}
// 누른 일을 하고, 잘못되면 까닭을 보여 준다.
const act = (fn) => async (e) => { alertUser(); try { await fn(e); } catch (err) { alertUser(err.message); if (err.status === 403) login(); } };

function login() { $('login').hidden = false; $('app').hidden = true; }
$('loginForm').onsubmit = (e) => { e.preventDefault(); key = $('key').value.trim(); load(); };

function take(data) {
  show = data;
  form = structuredClone(data.setup);
  form.card ??= data.cards[0].id;
  form.character ??= pickCard(form.card);
  if (!form.products.length) form.products = [EMPTY()];
  lines = structuredClone(data.script);
  draw();
}
const pickCard = (id) => { const c = show.cards.find((x) => x.id === id); return { image: c.image, mouth: c.mouth }; };

async function load() {
  try {
    take(await api('GET', 'show'));
    sessionStorage.setItem('ailive-key', key);
    $('login').hidden = true;
    $('app').hidden = false;
    link ??= createLink(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws`, hear, { key });
  } catch (e) { login(); if (key) alertUser(e.message); }
}

function hear(m) {
  if (m.t === 'state' && show && m.state !== show.state) api('GET', 'show').then(take).catch((e) => alertUser(e.message));
  if (m.t === 'say') $('now').textContent = m.text;
  if (m.t === 'cost') cost(m);
}
function cost(c) {
  $('cost').textContent = `쓴 금액 $${c.usd.toFixed(3)}${c.per_hour === null ? '' : ` · 1시간에 $${c.per_hour.toFixed(2)}`} · ${c.role === 'main' ? '메인 모델' : `예비 모델(${c.why})`}${c.stopped ? ' · 금액 한도에 닿아 승인한 대본으로만 진행' : ''}${c.voice ? '' : ' · 브라우저 음성'}`;
}

// ---- 그리기 ----
function draw() {
  const { state } = show;
  cost(show.cost);
  $('draft').hidden = state !== 'draft';
  $('onair').hidden = state === 'draft';
  $('liveTitle').textContent = { live: '방송 중', paused: '멈춤', ended: '방송이 끝났습니다' }[state] ?? '';
  $('pause').hidden = state !== 'live';
  $('resume').hidden = state !== 'paused';
  $('stop').hidden = !['live', 'paused'].includes(state);
  $('new').hidden = state !== 'ended';
  if (state !== 'live') $('now').textContent = '';
  $('summary').replaceChildren(...(show.summary ? [
    el('h3', { textContent: '판 것(모의)' }), el('ul', {}, ...show.summary.sold.map((s) => el('li', { textContent: `${s.name} ${s.qty}개, ${s.won.toLocaleString('ko-KR')}원` }))),
    el('h3', { textContent: '답하지 못한 질문' }), el('ul', {}, ...show.summary.unanswered.map((q) => el('li', { textContent: q })))] : []));
  $('card').replaceChildren(...show.cards.map((c) => el('option', { value: c.id, textContent: `${c.name} (${c.field})`, selected: c.id === form.card })));
  $('minutes').value = form.minutes;
  $('spin').value = form.spin_people;
  drawCharacter();
  drawGoods();
  drawScript();
}
function drawCharacter() { preview.set(form.character); $('mouthSize').value = form.character.mouth?.size ?? 0.12; }

function field(label, value, set, props = {}) {
  const input = el(props.rows ? 'textarea' : 'input', { value, ...props });
  input.oninput = () => { set(props.type === 'number' ? Number(input.value) : input.value); changed(); };
  return el('label', {}, label, input);
}
function drawGoods() {
  previews.forEach((v) => v.dispose());
  previews = [];
  $('goods').replaceChildren(...form.products.map((p, i) => {
    const photos = el('div', { className: 'photos' }, ...p.photos.map((u, n) => {
      const drop = el('button', { textContent: '빼기', type: 'button' });
      drop.onclick = () => { p.photos.splice(n, 1); changed(); drawGoods(); };
      return el('figure', {}, el('img', { src: u, alt: `사진 ${n + 1}` }), el('figcaption', { textContent: notes.get(u) ?? '' }), drop);
    }));
    const file = el('input', { type: 'file', multiple: true, accept: 'image/png,image/webp,image/jpeg' });
    file.onchange = act(async () => {
      for (const f of [...file.files].slice(0, 5 - p.photos.length)) { const u = await put(f, 'photo'); if (u) p.photos.push(u); }
      changed();
      drawGoods();
    });
    const box = el('div', { className: 'good' },
      el('div', { className: 'nums' }, field('상품 이름', p.name, (v) => { p.name = v; }, { maxLength: 40 }), field('가격(원)', p.price || '', (v) => { p.price = v; }, { type: 'number', min: 1 }), field('수량', p.stock, (v) => { p.stock = v; }, { type: 'number', min: 1 })),
      field('상품 정보(소재, 크기, 쓰는 법처럼 사실만 적으세요)', p.info, (v) => { p.info = v; }, { rows: 5, maxLength: 4000 }),
      el('label', {}, '사진 1~5장(20MB까지)', file), photos, solid(p));
    if (p.blanks.length) box.append(el('div', {}, el('b', { textContent: '정보에 없는 것: 알면 채우고, 모르면 비워 두세요. 비워 두면 AI가 모른다고 답합니다.' }), el('div', { className: 'blanks' }, ...p.blanks.map((b) => field(b.label, b.value, (v) => { b.value = v; }, { maxLength: 200 })))));
    if (form.products.length > 1) { const drop = el('button', { textContent: '이 상품 빼기', type: 'button' }); drop.onclick = () => { form.products.splice(i, 1); changed(); drawGoods(); }; box.append(drop); }
    return box;
  }));
  $('addGoods').hidden = form.products.length >= 5;
}
// 3D 파일 칸. 줄인 것을 바로 돌려 볼 수 있게 보인다.
let previews = [];
function solid(p) {
  const file = el('input', { type: 'file', accept: '.glb,model/gltf-binary' });
  const info = el('p', { className: 'info', textContent: notes.get(p.model) ?? '' });
  info.setAttribute('role', 'status');
  const box = el('div', {}, el('label', {}, '3D 파일(GLB 1개, 50MB까지, 없어도 됩니다)', file), info);
  file.onchange = act(async () => {
    if (!file.files[0]) return;
    const url = await put(file.files[0], 'model', (x) => { info.textContent = x; }).finally(() => { info.textContent = ''; });
    if (url) p.model = url;
    changed();
    drawGoods();
  });
  if (p.model) {
    const view = el('div', { className: 'solid' });
    const drop = el('button', { textContent: '3D 빼기', type: 'button' });
    drop.onclick = () => { p.model = null; changed(); drawGoods(); };
    box.append(view, drop);
    const url = p.model;
    import('./core/turntable.mjs').then((m) => m.createTurntable(view, url)).then((v) => { if (view.isConnected) previews.push(v); else v.dispose(); }).catch(() => { view.textContent = '이 브라우저에서는 3D를 미리 볼 수 없습니다.'; });
  }
  return box;
}
function drawScript() {
  const names = Object.fromEntries(show.setup.products.map((p) => [p.id, p.name]));
  const area = (label, list, set) => field(label, list.join('\n'), (v) => set(v.split('\n').map((x) => x.trim()).filter(Boolean)), { rows: Math.max(2, list.length) });
  $('script').replaceChildren(...(lines ? [area('여는 말(한 줄에 한마디)', lines.open, (v) => { lines.open = v; }), ...lines.topics.map((t, i) => {
    const must = el('input', { type: 'checkbox', checked: t.must });
    must.onchange = () => { t.must = must.checked; changed(); };
    const title = el('input', { type: 'text', value: t.title, maxLength: 40, ariaLabel: '이야기 제목' });
    title.oninput = () => { t.title = title.value; changed(); };
    const drop = el('button', { textContent: '빼기', type: 'button' });
    drop.onclick = () => { lines.topics.splice(i, 1); changed(); drawScript(); };
    return el('div', { className: 'topic' }, el('div', { className: 'bar' }, title, el('small', { textContent: names[t.product] }), el('label', {}, must, '꼭 할 이야기'), drop), area('할 말', t.lines, (v) => { t.lines = v; }));
  }), area('닫는 말', lines.close, (v) => { lines.close = v; })] : []));
  $('approve').disabled = !lines;
  $('start').disabled = !show.approved;
  $('ready').textContent = show.approved ? '승인했습니다. 시작할 수 있어요.' : '';
}
// 고친 것이 있으면 다시 승인해야 한다.
function changed() { show.approved = false; $('start').disabled = true; $('ready').textContent = ''; }

// ---- 하는 일 ----
const notes = new Map(); // 올린 그림의 주소 → 전후 크기
async function put(file, kind, tell) {
  const most = kind === 'model' ? 50 : 20;
  if (file.size > most * 1048576) throw new Error(`${file.name}: ${most}MB보다 큰 파일은 넣을 수 없습니다.`);
  let blob = file;
  let note;
  try {
    const made = kind === 'model' ? await (await import('./core/model.mjs')).shrinkModel(file, tell) : await shrinkImage(file, kind);
    blob = made.blob;
    if (kind === 'model') note = `${size(made.from.bytes)}, 면 ${made.from.tris.toLocaleString('ko-KR')}개 → ${size(made.to.bytes)}, 면 ${made.to.tris.toLocaleString('ko-KR')}개 (${(made.ms / 1000).toFixed(1)}초)${made.why ? `\n${made.why}` : ''}`;
    else note = `${made.from.width}×${made.from.height} ${size(made.from.bytes)} → ${made.to.width}×${made.to.height} ${size(made.to.bytes)} (${(made.ms / 1000).toFixed(1)}초)`;
  } catch (e) {
    if (!confirm(`${file.name}: 줄이지 못했습니다. ${e.message}\n원본 그대로 넣을까요?`)) return null;
    note = `원본 ${size(file.size)}`;
  }
  const { url } = await api('POST', `files/${kind}`, blob);
  notes.set(url, note);
  return url;
}
const saveSetup = async () => { const mine = lines; const data = await api('PUT', 'setup', form); take(data); if (mine && data.script) lines = mine; drawScript(); };

$('card').onchange = () => { form.card = $('card').value; form.character = pickCard(form.card); lines = null; changed(); drawCharacter(); drawScript(); };
$('charFile').onchange = act(async () => {
  const [f] = $('charFile').files;
  const url = f && await put(f, 'character');
  if (!url) return;
  form.character = { image: url, mouth: null };
  $('charInfo').textContent = notes.get(url);
  changed();
  drawCharacter();
});
$('preview').onclick = (e) => {
  const img = $('preview').querySelector('img').getBoundingClientRect();
  const [x, y] = [(e.clientX - img.left) / img.width, (e.clientY - img.top) / img.height];
  if (x < 0 || x > 1 || y < 0 || y > 1) return;
  form.character.mouth = { x, y, size: Number($('mouthSize').value) };
  changed();
  drawCharacter();
  tryMouth();
};
$('mouthSize').oninput = () => { if (!form.character.mouth) return; form.character.mouth.size = Number($('mouthSize').value); changed(); preview.set(form.character); tryMouth(); };
$('mouthOff').onclick = () => { form.character.mouth = null; changed(); drawCharacter(); };
function tryMouth() { trying = { at: performance.now(), ms: 3000, motion: 'greet', face: 'happy', mouth: '0473625140'.repeat(6) }; }
$('mouthTry').onclick = tryMouth;
$('minutes').oninput = () => { form.minutes = Number($('minutes').value); };
$('spin').oninput = () => { form.spin_people = Number($('spin').value); };
$('addGoods').onclick = () => { form.products.push(EMPTY()); changed(); drawGoods(); };
$('write').onclick = act(async () => {
  if (lines && !confirm('지금 대본을 지우고 새로 만들까요?')) return;
  $('write').disabled = true;
  $('writing').textContent = 'AI가 상품 정보를 읽고 대본을 쓰고 있어요. 30초쯤 걸려요.';
  try {
    lines = null;
    await saveSetup();
    const data = await api('POST', 'script');
    take(data);
    $('writing').textContent = data.by_ai ? '다 썼어요. 위의 노란 빈칸과 아래 대본을 확인하세요.' : 'AI를 부르지 못해 상품 정보를 그대로 읽는 대본을 만들었어요.';
  } catch (e) { $('writing').textContent = ''; throw e; } finally { $('write').disabled = false; }
});
$('approve').onclick = act(async () => {
  await saveSetup();
  const data = await api('PUT', 'script', lines);
  if (data.errors.length) { alertUser(`고쳐야 승인할 수 있습니다.\n${data.errors.join('\n')}`); return; }
  take(await api('POST', 'approve', { digest: data.digest }));
});
for (const [id, order, ask] of [['start', 'start'], ['pause', 'pause'], ['resume', 'resume'], ['stop', 'end', '방송을 끝낼까요? 하던 말도 바로 끊깁니다.'], ['new', 'new', '이 방송과 올린 그림을 지울까요?']]) {
  $(id).onclick = act(async () => { if (ask && !confirm(ask)) return; if (order === 'start') await saveSetup(); take(await api('POST', order)); });
}

(function frame() { const now = performance.now(); preview.draw(pose(trying, now)); requestAnimationFrame(frame); })();
load();
