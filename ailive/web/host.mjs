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
const preview = (window.__performer = createPerformer($('preview'), { onKind: (kind, why) => { $('bodyInfo').textContent = why; } }));
let studio = { saved: [], names: {}, more: {}, login: true, used: 0, most: 0, motions: [], whens: {}, style: {} }; // 저장한 캐릭터, 자세, 모션, 로그인 상태
let trying = null;
let catalog = []; // 상품 목록

const alertUser = (text) => { $('alert').textContent = $('editorAlert').textContent = text ?? ''; $('alert').hidden = !text; };

async function api(method, path, body) {
  const raw = body instanceof Blob;
  const res = await fetch(`/api/host/${path}`, { method, headers: { 'X-Host-Key': key, ...(raw ? {} : { 'Content-Type': 'application/json' }) }, body: raw ? body : body && JSON.stringify(body) });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw Object.assign(new Error(typeof data.detail === 'string' ? data.detail : '요청이 올바르지 않습니다.'), { status: res.status });
  return data;
}
// 누른 일을 하고, 잘못되면 까닭을 보여 준다.
const act = (fn) => async (e) => { alertUser(); try { await fn(e); } catch (err) { alertUser(err.message); if (err.status === 403) login(); } };

// 올리는 중이면 저장하지 않고, 저장하고 대본을 쓰는 동안은 준비 칸을 잠근다. 둘이 겹치면 진행자가 넣은 것이 말없이 사라진다.
let uploading = 0;
async function hold(fn) { uploading += 1; try { return await fn(); } finally { uploading -= 1; } }
function settled() { if (uploading) throw new Error('파일을 올리는 중입니다. 다 올린 뒤에 다시 눌러 주세요.'); }
async function locked(fn, writing = false) {
  settled();
  const [was, all] = [document.activeElement, [$('write'), $('script'), ...[...$('draft').children].filter((x) => !x.contains($('write')))]];
  const lock = (on) => { $('draft').classList.toggle('writing', on && writing); all.forEach((x) => { x.inert = on; }); };
  lock(true);
  try { return await fn(); } finally { lock(false); was?.focus({ preventScroll: true }); }
}

function login() { $('login').hidden = false; $('app').hidden = true; }
$('loginForm').onsubmit = (e) => { e.preventDefault(); key = $('key').value.trim(); load(); };

function take(data) {
  show = data;
  form = structuredClone(data.setup);
  form.card ??= data.cards[0].id;
  form.character ??= firstOne();
  lines = structuredClone(data.script);
  draw();
}
const firstOne = () => ({ image: show.first, mouth: null, kind: '2d' }); // 이 컴퓨터의 기본 캐릭터. 없으면 그림이 없다
const card = () => show.cards.find((c) => c.id === form.card);

async function load() {
  try {
    let trouble = '';
    catalog = await api('GET', 'goods').then((d) => d.goods, () => { trouble = '상품 목록을 읽지 못했습니다. 목록 없이도 방송은 할 수 있습니다.'; return []; });
    take(await api('GET', 'show'));
    if (trouble || show.note) alertUser([trouble, show.note].filter(Boolean).join(' '));
    api('GET', 'avatars').then((s) => { studio = s; drawCharacter(); }).catch((e) => alertUser(e.message)); // 늦어도 방송 조작은 바로 할 수 있다
    sessionStorage.setItem('ailive-key', key);
    $('login').hidden = true;
    $('app').hidden = false;
    link ??= createLink(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws`, hear, { key });
  } catch (e) { login(); if (key) alertUser(e.message); }
}

function hear(m) {
  if (m.t === 'state' && show && m.state !== show.state) api('GET', 'show').then(take).catch((e) => alertUser(e.message));
  if (m.t === 'stage' && show) { form.stage = m.stage; drawStages(); }
  if (m.t === 'say') $('now').textContent = m.text;
  if (m.t === 'cost') cost(m);
}
const clock = (s) => `${Math.floor(s / 60)}분 ${String(Math.round(s) % 60).padStart(2, '0')}초`;
function cost(c) {
  $('plan').replaceChildren(...(show?.state === 'draft' || !c.plan ? [] : c.plan.map((x) => el('li', { className: x.state, textContent: `${show.setup.products.find((p) => p.id === x.id)?.name}: ${
    { done: `${clock(x.s)} 소개함`, now: `지금 ${clock(x.gone ?? 0)}째 (예정 ${clock(x.s)})`, next: `예정 ${clock(x.s)}`, soldout: '다 팔려서 건너뜀' }[x.state]}` }))));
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
  $('spin').value = form.spin_people;
  drawStages();
  drawCharacter();
  drawGoods();
  drawScript();
}
let own = null; // 올린 배경 그림
function drawStages() {
  if (form.stage.startsWith('/media/')) own = form.stage;
  $('stages').replaceChildren(...Object.entries({ ...show.stages, ...(own ? { [own]: '내 그림' } : {}) }).map(([stage, name]) => {
    const seen = el('i', { className: { plain: 'plain', clear: 'see' }[stage] ?? '' });
    if (stage.startsWith('/')) seen.style.backgroundImage = `url("${stage}")`;
    const pick = el('button', { type: 'button' }, seen, name);
    pick.setAttribute('aria-pressed', stage === form.stage);
    pick.onclick = act(() => setStage(stage));
    return pick;
  }));
  $('preview').style.backgroundImage = form.stage.startsWith('/') ? `url("${form.stage}")` : '';
  $('preview').classList.toggle('see', form.stage === 'clear');
}
const setStage = (stage) => api('PUT', 'stage', { stage }); // 바뀐 소식은 모든 화면과 함께 받는다
$('stageFile').onchange = act(async () => {
  const [f] = $('stageFile').files;
  $('stageFile').value = '';
  const url = f && await put(f, 'stage');
  if (url) await setStage(url);
});
const mine = () => studio.saved.find((a) => a.image === form.character.image); // 지금 고른 저장한 캐릭터
function drawCharacter() {
  $('mouthSize').value = form.character.mouth?.size ?? 0.12;
  const a = mine();
  const poses = Object.fromEntries(Object.entries(a?.poses ?? {}).filter(([, p]) => p.on).map(([n, p]) => [n, { url: p.url, mouth: p.mouth }]));
  if (a && Object.keys(poses).length) poses.base = a.stand;
  $('noCharacter').hidden = Boolean(form.character.image);
  $('preview').hidden = !form.character.image;
  preview.set({ ...form.character, style: a?.style ?? card().style, poses, body: a?.body && { url: `/avatar/${a.key}/${a.body.file}`, face: a.body.face } });
  drawBack(a);
  drawVoice(a);
  drawStudio(a);
}
// 배경을 지운 캐릭터는 원본과 짝으로 저장되어 있다. 잘못 지워졌으면 원본으로 되돌린다(LC-130).
function drawBack(a) {
  $('charBack').hidden = !a?.pair || form.character.kind === '3d';
  if (!a?.pair) return;
  $('backSeen').src = a.image;
  for (const [id, clear] of [['backClear', true], ['backWhole', false]]) {
    $(id).setAttribute('aria-pressed', a.pair.clear === clear);
    $(id).disabled = Object.values(a.work).includes('만드는 중');
  }
}
const mouths = new Map(); // 캐릭터 그림 → 눌러 정한 입의 자리. 두 그림은 크기가 달라 자리도 다르다
const pickBack = (clear) => act(async () => {
  const [{ pair }, { image, mouth }] = [mine(), form.character];
  if (pair.clear === clear) return;
  const next = `/avatar/${pair.key}/base.webp`;
  studio = await hold(() => api('PUT', `avatars/${pair.key}/pick`));
  mouths.set(image, mouth);
  form.character = { ...form.character, image: next, mouth: mouths.get(next) ?? null };
  changed();
  drawCharacter();
  $('charInfo').textContent = [clear ? '배경을 지운 그림을 씁니다.' : '배경이 있는 원본을 씁니다.', mouth && !form.character.mouth && '입의 자리는 다시 정해 주세요.'].filter(Boolean).join(' ');
});
$('backClear').onclick = pickBack(true);
$('backWhole').onclick = pickBack(false);
// 진행자가 고른 것 → 캐릭터를 보고 고른 것 → 카드의 목소리. 골라야 하면 빈 글.
function voiceNow(a) { return form.character.voice ?? (a?.voice ? a.voice.name ?? '' : card().voice); }
function drawVoice(a) {
  const name = voiceNow(a);
  $('voice').replaceChildren(...(name ? [] : [el('option', { value: '', textContent: '골라 주세요', selected: true, disabled: true })]), ...Object.entries(show.voices).map(([k, v]) => el('option', { value: k, textContent: `${k} (${v})`, selected: k === name })));
  $('hear').disabled = !name;
  const finding = a?.work.voice === '만드는 중';
  $('findVoice').disabled = !studio.login || finding;
  const failed = !finding && a?.work.voice ? `목소리를 고르지 못했습니다. ${a.work.voice} ` : '';
  $('voiceWhy').textContent = failed + (finding ? '캐릭터에 맞는 목소리를 고르는 중(30초쯤)' : form.character.voice || a?.voice?.by === 'host' ? '직접 고른 목소리입니다.'
    : a?.voice ? (a.voice.name ? `캐릭터를 보고 고른 목소리입니다. ${a.voice.why}` : `어떤 목소리가 맞을지 알기 어렵습니다. 들어 보고 골라 주세요. ${a.voice.why}`) : '진행자 카드의 목소리입니다.');
}
let agreed = false; // 그림을 보내도 되는지는 새 파일마다 한 번 묻는다
const SEND = '캐릭터 그림을 OpenAI로 보냅니다. ChatGPT 요금제의 사용량을 씁니다.';
const agree = () => (agreed ||= confirm(`${SEND}\n보낼까요?`));
$('findVoice').onclick = act(async () => {
  if (!agree()) return;
  await make(await keepCharacter(), ['voice']); // 고르지 못하면 직접 고른 목소리가 남는다
});
$('voice').onchange = act(async () => {
  const a = mine();
  try {
    if (a) studio = await api('PUT', `avatars/${a.key}/voice`, { name: $('voice').value });
    form.character.voice = a ? null : $('voice').value;
  } finally { drawCharacter(); } // 저장하지 못했으면 방송에 나갈 목소리로 되돌려 보인다
});
let sample = null;
$('hear').onclick = act(async () => {
  sample?.pause();
  const res = await fetch(`/api/host/voices/${voiceNow(mine())}`, { headers: { 'X-Host-Key': key } });
  if (!res.ok) throw new Error((await res.json()).detail);
  sample = new Audio(URL.createObjectURL(await res.blob()));
  sample.onended = () => URL.revokeObjectURL(sample.src);
  await sample.play();
});
function drawStudio(a) {
  const { names, more, login, used, most, whens } = studio;
  const work = a?.work ?? {};
  const [doing, busy] = [Object.keys({ ...names, ...more }).filter((n) => work[n] === '만드는 중').length, Object.values(work).includes('만드는 중')];
  const bare = form.character.kind === '3d' && !Object.keys(a?.poses ?? {}).length; // 3D만 있으면 자세 그림은 없어도 된다
  $('poses').hidden = $('makePoses').hidden = bare;
  $('flatMouth').hidden = bare || !form.character.image || Object.keys(a?.poses ?? {}).length > 0; // 자세마다 입의 자리가 따로 있다
  $('login2').hidden = login;
  const saved = studio.saved.filter((x) => !x.off || x === a); // 짝은 고른 쪽만 보인다
  $('savedOnes').replaceChildren(...(a ? [] : [el('option', { value: '', textContent: '고르지 않음', selected: true })]), ...saved.map((x, i) => el('option', { value: x.image, textContent: `캐릭터 ${saved.length - i} (자세 ${Object.keys(x.poses).length}장${x.body ? ', 3D' : ''})`, selected: x === a })));
  $('dropSaved').hidden = !a;
  for (const r of document.getElementsByName('kind')) { r.checked = r.value === (form.character.kind ?? '2d'); r.disabled = r.value === '3d' && !a?.body; }
  const missing = lacking(a).filter((n) => names[n]);
  $('makePoses').textContent = missing.length ? `자세 ${missing.length}장 만들기` : '자세를 모두 만들었습니다';
  $('makePoses').disabled = !login || !missing.length || doing > 0;
  $('making').textContent = [
    doing && `자세 만드는 중: ${doing}장 남음(한 장에 1~2분, 동시에 3장).`, work.motions === '만드는 중' && '모션 만드는 중(1~3분).', work.voice === '만드는 중' && '목소리 고르는 중.',
    a && !busy && a.motions.length && '이 캐릭터의 모션을 만들었습니다. 아래에서 움직여 보세요.',
    work.motions && work.motions !== '만드는 중' && `이 캐릭터의 모션을 만들지 못해 기본 모션으로 방송합니다. ${work.motions}`, `오늘 만든 그림 ${used}장, 하루 한도 ${most}장`].filter(Boolean).join('\n');
  $('makeMotions').textContent = a?.motions.length ? '모션 다시 만들기' : '이 캐릭터의 모션 만들기';
  $('makeMotions').disabled = !login || work.motions === '만드는 중';
  $('poses').replaceChildren(...(a ? Object.entries({ ...names, ...more }).map(([n, label]) => {
    const [p, work] = [a.poses[n], a.work[n]];
    const shot = el('div', { className: `shot${p && !p.on ? ' off' : ''}` }, ...(p ? [el('img', { src: p.url, alt: `${label} 자세` })] : [work ?? (more[n] ? '없어도 됩니다' : '없음')]));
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
  $('motions').replaceChildren(...Object.entries(whens).map(([w, label]) => el('optgroup', { label }, ...every().filter((m) => m.when === w).map((m) => el('option', { value: m.id, textContent: `${m.name}${m.own ? ' (직접 만듦)' : a?.motions.includes(m) ? ' (이 캐릭터)' : ''}` })))));
  if (every().some((m) => m.id === old)) $('motions').value = old;
  drawStyle(a);
  drawMotion();
  if (busy && !watching) watching = setTimeout(async () => { watching = null; try { studio = await api('GET', 'avatars'); drawCharacter(); } catch (e) { alertUser(e.message); } }, 2500);
}
let watching = null;
const every = () => [...(mine()?.motions ?? []), ...studio.motions]; // 이 캐릭터의 모션이 먼저다
const chosen = () => every().find((m) => m.id === $('motions').value);
function drawMotion() { $('dropMotion').hidden = !chosen()?.own; $('often').checked = styleNow().often.includes(chosen()?.id); }
// 움직임의 성격: 직접 고른 것이 캐릭터를 보고 고른 것보다 먼저다
const styleNow = () => mine()?.style ?? card().style ?? { speed: 1, size: 1, rest: 1, often: [] };
function drawStyle(a) {
  $('styleBox').hidden = !a;
  for (const [k, [min, max]] of Object.entries(studio.style)) Object.assign($(k), { min, max, value: styleNow()[k] });
  $('styleWhy').textContent = `${a?.style?.by === 'astra' ? '캐릭터를 보고 골랐습니다.' : a?.style ? '직접 고른 성격입니다.' : card().style ? '진행자 카드의 성격입니다.' : '보통입니다.'} 자주 쓰는 모션: ${every().filter((m) => styleNow().often.includes(m.id)).map((m) => m.name).join(', ') || '없음'}`;
}
for (const k of ['speed', 'size', 'rest', 'often']) $(k).onchange = act(async () => {
  const old = styleNow();
  const often = old.often.filter((i) => every().some((m) => m.id === i) && (k !== 'often' || i !== chosen().id)); // 지운 모션은 뺀다
  if (k === 'often' && $('often').checked) often.push(chosen().id);
  try {
    studio = await api('PUT', `avatars/${mine().key}/style`, { speed: Number($('speed').value), size: Number($('size').value), rest: Number($('rest').value), often });
  } finally { drawCharacter(); } // 저장하지 못했으면 되돌려 보인다
});
async function make(id, what) { studio = await api('POST', `avatars/${id}/poses`, { names: what }); drawCharacter(); }
// 이 캐릭터에 아직 없는 것
function lacking(a) { return [...(form.character.kind === '3d' ? [] : Object.keys(studio.names).filter((n) => !a?.poses[n])), ...(a?.motions.length ? [] : ['motions']), ...(a?.voice ? [] : ['voice'])]; }
async function changePose(a, name, change) { studio = await api('PUT', `avatars/${a.key}/poses/${name}`, change); drawCharacter(); }
// 고른 그림을 저장한 캐릭터로 바꾼다. 이미 저장한 것이면 그대로 쓴다. 직접 고른 목소리도 함께 저장한다.
const keepCharacter = () => hold(async () => {
  if (!mine()) {
    form.character.image = (await api('POST', 'avatars', { image: form.character.image })).image;
    studio = await api('GET', 'avatars');
    changed();
  }
  const [{ key: id }, name] = [mine(), form.character.voice];
  if (name) {
    studio = await api('PUT', `avatars/${id}/voice`, { name });
    form.character.voice = null;
  }
  return id;
});

function field(label, value, set, props = {}) {
  const input = el(props.rows ? 'textarea' : 'input', { value, ...props });
  input.oninput = () => { set(props.type === 'number' ? Number(input.value) : input.value); changed(); };
  return el('label', {}, label, input);
}
// 상품 → 지금 보이는 칸의 사진과 3D를 새로 그리는 함수. 칸을 모두 새로 그리면 적던 칸의 커서와 조합하던 한글이 사라진다.
const shown = new WeakMap();
const cuttings = new WeakMap(); // 상품 → 배경을 지우는 중인 일의 수
async function cutting(p, fn) {
  const count = (n) => { cuttings.set(p, (cuttings.get(p) ?? 0) + n); shown.get(p).photos(); };
  count(1);
  try { return await hold(fn); } finally { if (form.products.includes(p)) changed(); count(-1); } // 안 되어도 그때까지 들어간 것은 보인다
}
// 상품 하나를 고치는 칸들. views는 켜 둔 3D 미리 보기.
function goodForm(p, views) {
  const photos = el('div', { className: 'photos' });
  const said = el('p', { className: 'info' });
  said.setAttribute('role', 'status');
  const drawPhotos = () => {
    said.textContent = cuttings.get(p) ? CUTTING : '';
    photos.replaceChildren(...p.photos.map((u, n) => {
      const drop = el('button', { textContent: '빼기', type: 'button' });
      drop.onclick = () => { p.photos = p.photos.filter((x) => x !== u); changed(); drawPhotos(); };
      const swap = (label, to) => {
        const b = el('button', { textContent: label, type: 'button' });
        b.setAttribute('aria-pressed', isCut(u) === (to === cut));
        b.onclick = act(async () => {
          if (isCut(u) !== (to === cut)) await cutting(p, async () => { const got = await to(u); p.photos = p.photos.map((x) => (x === u ? got : x)); });
        });
        return b;
      };
      return el('figure', {}, el('img', { src: u, alt: `사진 ${n + 1}` }), el('div', { className: 'bar', role: 'group', ariaLabel: `사진 ${n + 1}의 배경` }, swap('투명', cut), swap('원본', whole)), el('figcaption', { textContent: notes.get(u) ?? '' }), drop);
    }));
  };
  const file = el('input', { type: 'file', multiple: true, accept: 'image/png,image/webp,image/jpeg' });
  file.onchange = act(async () => {
    const picked = [...file.files];
    file.value = ''; // 뺀 사진을 다시 고를 수 있다
    for (const f of picked.slice(0, 5 - p.photos.length)) {
      await cutting(p, async () => {
        const url = await put(f, 'photo');
        const got = url && await cut(url);
        if (got && p.photos.length < 5) p.photos.push(got);
      });
    }
  });
  const body = solid(p, views);
  shown.set(p, { photos: drawPhotos, solid: body.draw });
  drawPhotos();
  return el('div', { className: 'good' },
    el('div', { className: 'nums' }, field('상품 이름', p.name, (v) => { p.name = v; }, { maxLength: 40 }), field('가격(원)', p.price || '', (v) => { p.price = v; }, { type: 'number', min: 1 }), field('수량', p.stock, (v) => { p.stock = v; }, { type: 'number', min: 1 })),
    field('상품 정보(소재, 크기, 쓰는 법처럼 사실만 적으세요)', p.info, (v) => { p.info = v; }, { rows: 5, maxLength: 4000 }),
    el('label', {}, '사진 1~5장(20MB까지). 배경은 자동으로 지우고 원본도 남깁니다.', file), said, photos, body.box);
}
const views = { show: [], edit: [] };
const clear = (list) => list.splice(0).forEach((v) => v.dispose());
function drawGoods() {
  drawCatalog();
  clear(views.show);
  $('goods').replaceChildren(...form.products.map((p, i) => {
    const box = goodForm(p, views.show);
    const few = told(p);
    if (few < 3 && !p.blanks.length && !lines) p.blanks = show.fields.map((label) => ({ label, value: '' }));
    if (p.blanks.length) box[few < 3 ? 'prepend' : 'append'](el('div', {}, el('b', { textContent: '정보에 없는 것: 알면 채우고, 모르면 비워 두세요. 비워 두면 AI가 모른다고 답합니다.' }), el('div', { className: 'blanks' }, ...p.blanks.map((b) => field(b.label, b.value, (v) => { b.value = v; }, { maxLength: 200 })))));
    if (few < 5) box.prepend(el('p', { className: 'thin', textContent: `${few < 3 ? '정보를 더 적으면 대사가 좋아져요. ' : ''}지금 정보로는 5분을 채우기 어려워 비슷한 이야기가 나올 수 있어요. 아는 것을 더 적어 주세요.` }));
    const drop = el('button', { textContent: '이 상품 빼기', type: 'button' });
    drop.onclick = () => { form.products.splice(i, 1); changed(); drawGoods(); };
    box.append(drop);
    return box;
  }));
  drawTiming();
}
// 상품 정보가 몇 줄인가. 채운 빈칸도 센다.
const told = (p) => p.info.split(/\n|(?<=[.!?])\s+/).filter((x) => x.trim()).length + p.blanks.filter((b) => b.value.trim()).length;
// 방송 길이는 상품 수에 맞춘다: 상품마다 5~10분
function drawTiming() {
  const { least, most, low_s: low, high_s: high } = show.segment;
  const count = form.products.length;
  const n = Math.max(least, count);
  const shortest = form.minutes === Number($('minutes').min); // 가장 짧게 두었으면 상품 수가 바뀌어도 가장 짧게 둔다
  Object.assign($('minutes'), { min: (n * low) / 60, max: (n * high) / 60 });
  form.minutes = shortest ? (n * low) / 60 : Math.min((n * high) / 60, Math.max((n * low) / 60, form.minutes || 0));
  $('minutes').value = form.minutes;
  const each = clock((form.minutes * 60) / n);
  $('timing').textContent = count < least ? `상품을 ${least - count}개 더 넣어야 시작할 수 있어요(${least}~${most}개).` : `상품 ${count}개는 ${(n * low) / 60}~${(n * high) / 60}분 방송할 수 있어요. 예정: ${form.products.map((p) => `${p.name || '이름 없음'} ${each}`).join(', ')}`;
}
const copyOf = ({ id, field: _, ...g }) => ({ ...structuredClone(g), from: id });
function drawCatalog() {
  const full = form.products.length >= 5;
  $('picked').textContent = `${form.products.length}개 고름(3~5개)`;
  $('catalog').replaceChildren(...catalog.map((g) => {
    const at = form.products.findIndex((p) => p.from === g.id);
    const pick = el('button', { type: 'button', textContent: at < 0 ? '방송에 넣기' : '방송에서 빼기', disabled: at < 0 && full, className: at < 0 ? '' : 'main' });
    pick.onclick = () => { if (at < 0) form.products.push({ ...copyOf(g), blanks: [] }); else form.products.splice(at, 1); changed(); drawGoods(); };
    const fix = el('button', { type: 'button', textContent: '고치기', ariaLabel: `${g.name} 고치기` });
    fix.onclick = () => edit(g);
    const drop = el('button', { type: 'button', textContent: '지우기', ariaLabel: `${g.name} 지우기` });
    drop.onclick = act(async () => { if (confirm(`'${g.name}'을(를) 목록에서 지울까요? 되돌릴 수 없습니다.`)) { ({ goods: catalog } = await api('DELETE', `goods/${g.id}`)); drawCatalog(); } });
    return el('figure', { className: at < 0 ? '' : 'on' }, el('img', { src: g.photos[0], alt: '', loading: 'lazy' }), el('b', { textContent: g.name }),
      el('span', {}, `${g.price.toLocaleString('ko-KR')}원 · ${g.stock}개`), el('small', {}, ...(g.demo ? [el('span', { className: 'demo', textContent: '시연용' }), ` ${g.field}`] : [])), pick, el('div', { className: 'bar' }, fix, drop));
  }));
}
// 목록의 상품을 등록하거나 고치는 창
let editing = null;
function edit(g) {
  editing = { id: g?.id, good: g ? structuredClone(g) : EMPTY() };
  $('editorTitle').textContent = g ? '상품 고치기' : '새 상품 등록';
  alertUser();
  drawEditor();
  $('editor').showModal();
}
function drawEditor() { clear(views.edit); $('editing').replaceChildren(goodForm(editing.good, views.edit)); }
$('newGood').onclick = () => edit();
$('cancelGood').onclick = () => $('editor').close();
$('editor').onclose = () => { clear(views.edit); $('editing').replaceChildren(); alertUser(); };
$('keepGood').onclick = act(async () => {
  settled();
  const { id, good } = editing;
  const old = catalog.find((g) => g.id === id);
  const got = await api(id ? 'PUT' : 'POST', id ? `goods/${id}` : 'goods', good);
  catalog = got.goods;
  const [now, at] = [catalog.find((g) => g.id === got.saved), form.products.findIndex((p) => p.from === got.saved)];
  $('editor').close();
  if (at >= 0) { // 이번 방송에 넣어 둔 상품이면 함께 고친다. 이번 방송에서만 고친 칸은 그대로 둔다
    const p = form.products[at];
    for (const k of Object.keys(good)) if (JSON.stringify(p[k]) === JSON.stringify(old[k])) p[k] = structuredClone(now[k]);
    changed();
  }
  drawGoods();
});
// 3D 파일 칸. 줄인 것을 바로 돌려 볼 수 있게 보인다.
function solid(p, views) {
  const file = el('input', { type: 'file', accept: '.glb,model/gltf-binary' });
  const info = el('p', { className: 'info' });
  info.setAttribute('role', 'status');
  const seen = el('div');
  let turning = null;
  const draw = () => {
    if (views.includes(turning)) views.splice(views.indexOf(turning), 1)[0].dispose();
    info.textContent = notes.get(p.model) ?? '';
    seen.replaceChildren();
    if (!p.model) return;
    const view = el('div', { className: 'solid' });
    const drop = el('button', { textContent: '3D 빼기', type: 'button' });
    drop.onclick = () => { p.model = null; changed(); draw(); };
    seen.append(view, drop);
    const url = p.model;
    import('./core/turntable.mjs').then((m) => m.createTurntable(view, url)).then((v) => { if (view.isConnected) { views.push(v); turning = v; } else v.dispose(); }).catch(() => { view.textContent = '이 브라우저에서는 3D를 미리 볼 수 없습니다.'; });
  };
  file.onchange = act(async () => {
    const [f] = file.files;
    if (!f) return;
    file.value = '';
    try { p.model = await hold(() => put(f, 'model', (x) => { info.textContent = x; })) ?? p.model; } finally { if (form.products.includes(p)) changed(); shown.get(p).solid(); }
  });
  draw();
  return { box: el('div', {}, el('label', {}, '3D 파일(GLB 1개, 50MB까지, 없어도 됩니다)', file), info, seen), draw };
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
    return el('div', { className: 'topic' }, el('div', { className: 'bar' }, title, el('small', { textContent: [names[t.product], show.parts[t.part]].filter(Boolean).join(' · ') }), el('label', {}, must, '꼭 할 이야기'), drop), area('할 말', t.lines, (v) => { t.lines = v; }));
  }), area('닫는 말', lines.close, (v) => { lines.close = v; }),
    ...(lines.lines ? [el('p', { textContent: '방송 중에 돌려 쓰는 문장입니다. {who}, {item} 같은 자리는 그대로 두세요. 이름과 수가 그 자리에 들어갑니다.' }), ...Object.entries(show.pools).map(([k, label]) => area(label, lines.lines[k] ?? [], (v) => { lines.lines[k] = v; }))] : [])] : []));
  $('start').disabled = !show.approved;
  $('ready').textContent = show.approved ? '승인했습니다. 시작할 수 있어요.' : '';
}
// 고친 것이 있으면 다시 승인해야 한다. 상품 목록을 고치는 창은 방송과 상관없다.
function changed() { if ($('editor').open) return; show.approved = false; $('start').disabled = true; $('ready').textContent = ''; }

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
// 배경을 지운 그림의 주소. 지우지 못하면 까닭을 알리고 원본의 주소를 돌려준다(LC-130).
const CUTTING = '사진의 배경을 지우는 중입니다(한 장에 10초쯤).';
const isCut = (url) => /\/cut-[^/]+$/.test(url);
const whole = async (url) => url.replace('/cut-', '/'); // 원본
async function cut(url) {
  const got = await api('POST', 'cutout', { url }).catch((e) => ({ url, why: `배경을 지우지 못했어요. 원본 사진을 씁니다. ${e.message}` }));
  if (got.why) alertUser(got.why);
  notes.set(got.url, [notes.get(url), got.why].filter(Boolean).join('\n'));
  return got.url;
}
// 준비 내용을 저장한다. 고치던 대본은 남기고, 뺀 상품의 이야기는 빼고, 더한 상품의 이야기는 붙인다. 더한 것이 있으면 true.
async function saveSetup() {
  const [mine, old] = [lines, new Set(show.setup.products.map((p) => p.id))];
  const data = await api('PUT', 'setup', form);
  take(data);
  if (!mine) return false;
  const ids = new Set(data.setup.products.map((p) => p.id));
  const added = (data.script?.topics ?? []).filter((t) => !old.has(t.product));
  lines = { ...mine, topics: [...mine.topics.filter((t) => ids.has(t.product) && ids.has(t.to ?? t.product)), ...added] };
  if (JSON.stringify(lines) !== JSON.stringify(data.script)) changed(); // 서버가 승인했다는 것은 서버의 대본이다. 보이는 대본이 다르면 승인한 것이 아니다
  drawScript();
  return added.length > 0;
}

$('card').onchange = () => { if (lines && !confirm('카드를 바꾸면 지금 대본이 지워집니다. 바꿀까요?')) { $('card').value = form.card; return; } form.card = $('card').value; lines = null; changed(); drawCharacter(); drawScript(); };
const isBody = (f) => /\.(glb|vrm)$/i.test(f.name);
// 넣은 파일을 진행자로 쓴다. 한 번 확인받으면 자세, 모션, 목소리를 이어서 만든다. 전에 넣은 파일이면 만들어 둔 것을 쓴다.
async function bring(f) {
  const tell = (x) => { $('charInfo').textContent = x; };
  const body = isBody(f);
  if (f.size > (body ? 50 : 20) * 1048576) throw new Error(`${body ? 50 : 20}MB보다 큰 파일은 넣을 수 없습니다.`);
  const source = crypto.subtle ? [...new Uint8Array(await crypto.subtle.digest('SHA-256', await f.arrayBuffer()))].map((b) => b.toString(16).padStart(2, '0')).join('') : null;
  let note = '전에 넣은 파일입니다. 만들어 둔 것을 씁니다.';
  uploading += 1;
  try {
    studio = await api('GET', 'avatars');
    let image = studio.saved.find((a) => source && !a.off && (body ? a.body?.source : a.source) === source)?.image;
    if (!image) {
      const made = body && await (await import('./core/model.mjs')).shrinkBody(f, tell);
      let url = await put(body ? new File([await fullPhoto(made.blob)], '정면.png') : f, 'character');
      if (!url) { tell(''); return; }
      if (!body && url.startsWith('/media/')) { tell(CUTTING); url = await cut(url); }
      const got = await api('POST', 'avatars', { image: url, source: body ? null : source });
      image = got.image;
      if (body) await api('PUT', `avatars/${got.key}/body${source ? `?source=${source}` : ''}`, made.blob);
      note = body ? shrunk(made) : notes.get(url) ?? note;
    }
    studio = await api('GET', 'avatars');
    form.character = { image, mouth: null, kind: body ? '3d' : '2d' };
  } catch (e) { tell(''); throw e; } finally { uploading -= 1; }
  agreed = false;
  changed();
  drawCharacter();
  tell(note);
  const [a, todo] = [mine(), lacking(mine())];
  await preview.ready();
  const face = body && preview.body?.needsFace && !a.body.face;
  if (!todo.length && !face) return;
  if (!studio.login) { tell(`${note}\n로그인하면 이 캐릭터에 맞는 자세와 모션, 목소리를 만들 수 있습니다. 지금은 기본 모션으로 움직입니다.`); return; }
  if (a.pair) await new Promise((ok) => { setTimeout(ok, 300); }); // 배경을 지운 그림이 창 뒤에 먼저 보인다
  agreed = confirm(`${a.pair?.clear ? '배경을 지운 그림으로 만듭니다. 캐릭터 그림의 눈이나 옷에 초록색이 비치면 취소하고 "원본"을 누르세요.\n\n' : ''}${SEND}\n${body ? '3D 파일은 보내지 않고 정면을 찍은 그림만 보내 모션 10개와 목소리를 만듭니다.' : `자세 그림 ${todo.filter((n) => studio.names[n]).length}장과 모션 10개, 목소리를 만듭니다.`}\n만들까요?`);
  if (!agreed) return;
  if (todo.length) await make(a.key, todo);
  if (face) await findFace(a.key);
}
const shrunk = (made) => `${size(made.from.bytes)}, 면 ${made.from.tris.toLocaleString('ko-KR')}개 → ${size(made.to.bytes)}, 면 ${made.to.tris.toLocaleString('ko-KR')}개 (${(made.ms / 1000).toFixed(1)}초)${made.why ? `\n${made.why}` : ''}`;
// 3D의 온몸을 정면에서 찍은 그림
async function fullPhoto(blob) {
  const url = URL.createObjectURL(blob);
  try {
    const view = await (await import('./core/body.mjs')).createBody(document.createElement('div'), url);
    try { return await view.full(); } finally { view.dispose(); }
  } finally { URL.revokeObjectURL(url); }
}
async function findFace(id) {
  const tell = (x) => { $('bodyInfo').textContent = x; };
  tell('얼굴에서 입의 자리를 찾는 중(30초쯤)');
  try {
    studio = await api('PUT', `avatars/${id}/face`, await preview.body.photo());
    drawCharacter();
    await preview.ready();
    tell(preview.body && !preview.body.hasFace ? '찾은 자리가 얼굴에 닿지 않아 입을 붙이지 못했습니다. 고갯짓과 자막으로 말합니다.' : '');
  } catch (e) { tell(`입의 자리를 찾지 못했습니다. 고갯짓과 자막으로 말합니다. ${e.message}`); }
}
$('charFile').onchange = act(async () => {
  const [f] = $('charFile').files;
  $('charFile').value = '';
  if (f) await bring(f);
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
  form.character = a ? { image: a.image, mouth: null, kind: a.body ? '3d' : '2d' } : firstOne();
  agreed = false;
  changed();
  drawCharacter();
};
$('dropSaved').onclick = act(async () => {
  if (!confirm('이 캐릭터와 만든 자세, 3D 파일을 지울까요? 다시 만들려면 그림을 또 써야 합니다.')) return;
  const { key: id } = mine();
  show.first = (await api('DELETE', `avatars/${id}`)).first;
  form.character = firstOne();
  studio.saved = studio.saved.filter((a) => a.key !== id && a.pair?.key !== id);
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
  if (agree()) await make(id, lacking(mine()));
});
$('makeMotions').onclick = act(async () => { if (agree()) await make(await keepCharacter(), ['motions']); });
$('bodyFile').onchange = act(async () => {
  const [f] = $('bodyFile').files;
  if (!f) return;
  const tell = (x) => { $('bodyInfo').textContent = x; };
  try {
    if (f.size > 50 * 1048576) throw new Error('50MB보다 큰 파일은 넣을 수 없습니다.');
    const id = await keepCharacter();
    const made = await hold(async () => {
      const m = await (await import('./core/model.mjs')).shrinkBody(f, tell);
      studio = await api('PUT', `avatars/${id}/body`, m.blob);
      return m;
    });
    const said = shrunk(made);
    if (mine()?.key !== id) { drawCharacter(); tell(`${said}\n그사이 다른 캐릭터를 골랐습니다. 저장한 캐릭터에서 다시 고르세요.`); return; }
    form.character.kind = '3d';
    changed();
    drawCharacter();
    await preview.ready();
    tell(said);
    if (preview.body?.needsFace && studio.login && agree()) await findFace(id);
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
$('minutes').onchange = () => { form.minutes = Number($('minutes').value); drawTiming(); };
$('spin').oninput = () => { form.spin_people = Number($('spin').value); };
$('write').onclick = act(async () => {
  settled();
  if (lines && !confirm('지금 대본을 지우고 새로 만들까요?')) return;
  $('writing').textContent = 'AI가 상품 정보를 읽고 대본을 쓰고 있어요. 30초쯤 걸려요. 그동안 준비 칸은 잠가 둡니다.';
  try {
    await locked(async () => {
      await saveSetup();
      changed();
      const data = await api('POST', 'script'); // 실패하면 고치던 대본이 그대로 남는다
      take(data);
      $('writing').textContent = data.by_ai ? '다 썼어요. 위의 노란 빈칸과 아래 대본을 확인하세요.' : 'AI를 부르지 못해 상품 정보를 그대로 읽는 대본을 만들었어요.';
    }, true);
  } catch (e) { $('writing').textContent = ''; throw e; }
});
$('approve').onclick = act(() => locked(async () => {
  if (!lines) throw new Error('대본을 먼저 만들어 주세요.');
  const added = await saveSetup();
  changed(); // 끝까지 가야 승인한 것이다
  const data = await api('PUT', 'script', lines);
  if (data.errors.length) { alertUser(`고쳐야 승인할 수 있습니다.\n${data.errors.join('\n')}`); return; }
  if (added) { take(data); alertUser('더한 상품의 이야기를 대본 끝에 붙이고, 정보에 없는 것을 노란 빈칸으로 남겼습니다. 읽고 다시 승인하세요.'); return; }
  take(await api('POST', 'approve', { digest: data.digest }));
}));
$('start').onclick = act(() => locked(async () => {
  await saveSetup();
  const short = show.segment.least - form.products.length;
  if (short > 0) throw new Error(`상품을 ${show.segment.least}개 이상 넣어야 시작할 수 있습니다. ${short}개를 더 넣어 주세요.`);
  if (!show.approved) throw new Error('보이는 대본을 승인해야 시작할 수 있습니다. 읽고 다시 승인하세요.');
  take(await api('POST', 'start', { digest: show.digest }));
}));
for (const [id, order, ask] of [['pause', 'pause'], ['resume', 'resume'], ['stop', 'end', '방송을 끝낼까요? 하던 말도 바로 끊깁니다.'], ['new', 'new', '이 방송과 올린 그림을 지울까요?']]) {
  $(id).onclick = act(async () => { if (ask && !confirm(ask)) return; const data = await api('POST', order); if (order === 'new') own = null; take(data); });
}

(function frame() { const now = performance.now(); preview.draw(trying, now); requestAnimationFrame(frame); })();
load();
