// 준비 화면. 진행자의 열쇠는 이 탭에만 두고, 주소에서는 바로 지운다.
import { shrinkImage } from './core/image.mjs';
import { createLink } from './core/link.mjs';
import { createPerformer } from './core/performer.mjs';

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
const preview = (window.__performer = createPerformer($('preview'), { onKind: (kind, why) => { if (why) $('bodyInfo').textContent = why; } }));
let studio = { saved: [], names: {}, login: true, used: 0, most: 0, motions: [], whens: {} }; // 저장한 캐릭터, 자세, 모션, 로그인 상태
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
const pickCard = (id) => { const c = show.cards.find((x) => x.id === id); return { image: c.image, mouth: c.mouth, kind: '2d' }; };

async function load() {
  try {
    take(await api('GET', 'show'));
    api('GET', 'avatars').then((s) => { studio = s; drawCharacter(); }).catch((e) => alertUser(e.message)); // 늦어도 방송 조작은 바로 할 수 있다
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
  $('trouble').textContent = show.trouble ?? '';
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
const mine = () => studio.saved.find((a) => a.image === form.character.image); // 지금 고른 저장한 캐릭터
function drawCharacter() {
  $('mouthSize').value = form.character.mouth?.size ?? 0.12;
  const a = mine();
  const poses = Object.fromEntries(Object.entries(a?.poses ?? {}).filter(([, p]) => p.on).map(([n, p]) => [n, { url: p.url, mouth: p.mouth }]));
  if (a && Object.keys(poses).length) poses.base = a.stand;
  preview.set({ ...form.character, poses, body: a?.body && { url: `/avatar/${a.key}/${a.body.file}`, face: a.body.face } });
  drawStudio(a);
}
function drawStudio(a) {
  const { names, login, used, most, motions, whens } = studio;
  const doing = Object.values(a?.work ?? {}).filter((x) => x === '만드는 중').length;
  $('flatMouth').hidden = Object.keys(a?.poses ?? {}).length > 0; // 자세마다 입의 자리가 따로 있다
  $('login2').hidden = login;
  $('savedOnes').replaceChildren(el('option', { value: '', textContent: '고르지 않음', selected: !a }), ...studio.saved.map((x, i) => el('option', { value: x.image, textContent: `캐릭터 ${studio.saved.length - i} (자세 ${Object.keys(x.poses).length}장${x.body ? ', 3D' : ''})`, selected: x === a })));
  $('dropSaved').hidden = !a;
  for (const r of document.getElementsByName('kind')) { r.checked = r.value === (form.character.kind ?? '2d'); r.disabled = r.value === '3d' && !a?.body; }
  const missing = Object.keys(names).filter((n) => !a?.poses[n]);
  $('makePoses').textContent = missing.length ? `자세 ${missing.length}장 만들기` : '자세를 모두 만들었습니다';
  $('makePoses').disabled = !login || !missing.length || doing > 0;
  $('making').textContent = `${doing ? `만드는 중: ${doing}장 남음(한 장에 1~2분, 동시에 3장). ` : ''}지금까지 만든 그림 ${used}장, 한도 ${most}장`;
  $('poses').replaceChildren(...(a ? Object.entries(names).map(([n, label]) => {
    const [p, work] = [a.poses[n], a.work[n]];
    const shot = el('div', { className: `shot${p && !p.on ? ' off' : ''}` }, ...(p ? [el('img', { src: p.url, alt: `${label} 자세` })] : [work ?? '없음']));
    if (p?.mouth) shot.append(Object.assign(el('i'), { style: `left:${p.mouth.x * 100}%;top:${p.mouth.y * 100}%` }));
    if (p) shot.onclick = act(async (e) => {
      const box = shot.getBoundingClientRect();
      await changePose(a, n, { mouth: { x: (e.clientX - box.left) / box.width, y: (e.clientY - box.top) / box.height, size: p.mouth?.size ?? 0.025, tilt: p.mouth?.tilt ?? 0 } });
    });
    const again = el('button', { type: 'button', textContent: p ? '다시 만들기' : '만들기', disabled: !login || work === '만드는 중' });
    again.onclick = act(() => make(a.key, [n]));
    const off = el('button', { type: 'button', textContent: p?.on ? '빼기' : '넣기', hidden: !p });
    off.onclick = act(() => changePose(a, n, { on: !p.on }));
    return el('figure', {}, shot, el('b', { textContent: label }), ...(p && work ? [el('small', { textContent: work })] : []), el('div', { className: 'bar' }, again, off));
  }) : []));
  const old = $('motions').value;
  $('motions').replaceChildren(...Object.entries(whens).map(([w, label]) => el('optgroup', { label }, ...motions.filter((m) => m.when === w).map((m) => el('option', { value: m.id, textContent: `${m.name}${m.own ? ' (직접 만듦)' : ''}` })))));
  if (motions.some((m) => m.id === old)) $('motions').value = old;
  drawMotion();
  if (doing && !watching) watching = setTimeout(async () => { watching = null; try { studio = await api('GET', 'avatars'); drawCharacter(); } catch (e) { alertUser(e.message); } }, 2500);
}
let watching = null;
const chosen = () => studio.motions.find((m) => m.id === $('motions').value);
function drawMotion() { $('dropMotion').hidden = !chosen()?.own; }
async function make(id, poses) { studio = await api('POST', `avatars/${id}/poses`, { names: poses }); drawCharacter(); }
async function changePose(a, name, change) { studio = await api('PUT', `avatars/${a.key}/poses/${name}`, change); drawCharacter(); }
// 고른 그림을 저장한 캐릭터로 바꾼다. 이미 저장한 것이면 그대로 쓴다.
async function keepCharacter() {
  if (!mine()) {
    form.character.image = (await api('POST', 'avatars', { image: form.character.image })).image;
    studio = await api('GET', 'avatars');
    changed();
  }
  return mine().key;
}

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
// 준비 내용을 저장한다. 고치던 대본은 남기고, 뺀 상품의 이야기는 빼고, 더한 상품의 이야기는 붙인다. 더한 것이 있으면 true.
async function saveSetup() {
  const [mine, old] = [lines, new Set(show.setup.products.map((p) => p.id))];
  const data = await api('PUT', 'setup', form);
  take(data);
  if (!mine || !data.script) return false;
  const ids = new Set(data.setup.products.map((p) => p.id));
  const added = data.script.topics.filter((t) => !old.has(t.product));
  lines = { ...mine, topics: [...mine.topics.filter((t) => ids.has(t.product)), ...added] };
  drawScript();
  return added.length > 0;
}

$('card').onchange = () => { if (lines && !confirm('카드를 바꾸면 지금 대본이 지워집니다. 바꿀까요?')) { $('card').value = form.card; return; } form.card = $('card').value; form.character = pickCard(form.card); lines = null; changed(); drawCharacter(); drawScript(); };
$('charFile').onchange = act(async () => {
  const [f] = $('charFile').files;
  const url = f && await put(f, 'character');
  if (!url) return;
  form.character = { image: url, mouth: null, kind: '2d' };
  studio = await api('GET', 'avatars');
  $('charInfo').textContent = notes.get(url);
  changed();
  drawCharacter();
});
$('preview').onclick = (e) => {
  if (preview.kind === '3d' || Object.keys(mine()?.poses ?? {}).length) return; // 자세마다 아래에서 정한다
  const img = $('preview').querySelector('img').getBoundingClientRect();
  const [x, y] = [(e.clientX - img.left) / img.width, (e.clientY - img.top) / img.height];
  if (x < 0 || x > 1 || y < 0 || y > 1) return;
  form.character.mouth = { x, y, size: Number($('mouthSize').value) };
  changed();
  drawCharacter();
  tryMouth();
};
$('mouthSize').oninput = () => { if (!form.character.mouth) return; form.character.mouth.size = Number($('mouthSize').value); changed(); drawCharacter(); tryMouth(); };
$('mouthOff').onclick = () => { form.character.mouth = null; changed(); drawCharacter(); };
function tryMouth() { trying = { at: performance.now(), ms: 3000, face: 'happy', mouth: '0473625140'.repeat(6), moves: chosen() }; }
$('mouthTry').onclick = tryMouth;
$('savedOnes').onchange = () => {
  const a = studio.saved.find((x) => x.image === $('savedOnes').value);
  form.character = a ? { image: a.image, mouth: null, kind: a.body ? '3d' : '2d' } : pickCard(form.card);
  changed();
  drawCharacter();
};
$('dropSaved').onclick = act(async () => {
  if (!confirm('이 캐릭터와 만든 자세, 3D 파일을 지울까요? 다시 만들려면 그림을 또 써야 합니다.')) return;
  await api('DELETE', `avatars/${mine().key}`);
  form.character = pickCard(form.card);
  studio = await api('GET', 'avatars');
  changed();
  drawCharacter();
});
for (const r of document.getElementsByName('kind')) r.onchange = () => { form.character.kind = r.value; changed(); drawCharacter(); };
$('openLogin').onclick = act(async () => {
  await api('POST', 'login');
  $('login2').append(' 열린 창에서 로그인한 뒤 이 화면으로 돌아오세요.');
});
window.addEventListener('focus', async () => { if (!studio.login) try { studio = await api('GET', 'avatars'); drawCharacter(); } catch { /* 다음에 다시 본다 */ } });
$('makePoses').onclick = act(async () => {
  const id = await keepCharacter();
  await make(id, Object.keys(studio.names).filter((n) => !mine().poses[n]));
});
$('bodyFile').onchange = act(async () => {
  const [f] = $('bodyFile').files;
  if (!f) return;
  const tell = (x) => { $('bodyInfo').textContent = x; };
  try {
    if (f.size > 50 * 1048576) throw new Error('50MB보다 큰 파일은 넣을 수 없습니다.');
    const id = await keepCharacter();
    const made = await (await import('./core/model.mjs')).shrinkBody(f, tell);
    studio = await api('PUT', `avatars/${id}/body`, made.blob);
    const said = `${size(made.from.bytes)}, 면 ${made.from.tris.toLocaleString('ko-KR')}개 → ${size(made.to.bytes)}, 면 ${made.to.tris.toLocaleString('ko-KR')}개 (${(made.ms / 1000).toFixed(1)}초)${made.why ? `\n${made.why}` : ''}`;
    if (mine()?.key !== id) { drawCharacter(); tell(`${said}\n그사이 다른 캐릭터를 골랐습니다. 저장한 캐릭터에서 다시 고르세요.`); return; }
    form.character.kind = '3d';
    changed();
    drawCharacter();
    await preview.ready();
    if (!preview.body) return;
    tell(`${said}\n얼굴에서 입의 자리를 찾는 중(30초쯤)`);
    try {
      studio = await api('PUT', `avatars/${id}/face`, await preview.body.photo());
      drawCharacter();
      tell(said);
    } catch (e) { tell(`${said}\n입의 자리를 찾지 못했습니다. 고갯짓과 자막으로 말합니다. ${e.message}`); }
  } catch (e) { tell(''); throw e; } finally { $('bodyFile').value = ''; }
});
$('motions').onchange = drawMotion;
$('tryMotion').onclick = () => { trying = { at: performance.now(), ms: 6000, face: 'neutral', mouth: '0473625140'.repeat(12), moves: chosen() }; };
$('dropMotion').onclick = act(async () => { studio = await api('DELETE', `motions/${chosen().id}`); drawCharacter(); });
$('wishForm').onsubmit = act(async (e) => {
  e.preventDefault();
  $('wishing').textContent = '모션을 만드는 중(30초쯤)';
  try {
    studio = await api('POST', 'motions', { wish: $('wish').value });
    drawCharacter();
    $('motions').value = studio.made;
    drawMotion();
    $('tryMotion').click();
    $('wish').value = '';
  } finally { $('wishing').textContent = ''; }
});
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
  if (!lines) throw new Error('대본을 먼저 만들어 주세요.');
  const added = await saveSetup();
  const data = await api('PUT', 'script', lines);
  if (data.errors.length) { alertUser(`고쳐야 승인할 수 있습니다.\n${data.errors.join('\n')}`); return; }
  if (added) { take(data); alertUser('더한 상품의 이야기를 대본 끝에 붙이고, 정보에 없는 것을 노란 빈칸으로 남겼습니다. 읽고 다시 승인하세요.'); return; }
  take(await api('POST', 'approve', { digest: data.digest }));
});
for (const [id, order, ask] of [['start', 'start'], ['pause', 'pause'], ['resume', 'resume'], ['stop', 'end', '방송을 끝낼까요? 하던 말도 바로 끊깁니다.'], ['new', 'new', '이 방송과 올린 그림을 지울까요?']]) {
  $(id).onclick = act(async () => { if (ask && !confirm(ask)) return; if (order === 'start') await saveSetup(); take(await api('POST', order)); });
}

(function frame() { const now = performance.now(); preview.draw(trying, now); requestAnimationFrame(frame); })();
load();
