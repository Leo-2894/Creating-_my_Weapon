// 진행자 그림의 자리 하나. 자세 그림이 여러 장이면 겹쳐 두고 부드럽게 바꾼다. pose()가 준 값만 그린다.
import { breath, glide } from './stage.mjs';

const calm = globalThis.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
const DIP_MS = 130; // 그림을 바꾸기 전에 몸을 낮추는 시간
const IN_MS = 20; // 새 그림이 나타나는 시간(한두 장면). 다 나타난 뒤에 앞의 그림을 지워 사이에 비지 않는다. 길면 손과 머리카락이 둘로 보인다
const OUT_MS = 20;
const ROW = 2; // 한 번에 옮기는 가로줄의 두께(화면 점의 반)
const SIDE = 0.2; // 휜 몸이 잘리지 않게 양옆에 두는 자리(그림 폭의 비율). base.css의 canvas와 같다
const STAY_MS = 450; // 그림 하나를 적어도 이만큼 보인다. 짧은 몸짓은 그림을 바꾸지 않고 몸만 움직인다

// 그림이 바뀌는 앞뒤의 몸짓 -1~1. 몸을 낮추며 바꾸고, 살짝 넘치게 일어나 멈춘다. u: 낮추기 시작한 뒤의 시간(ms)
export function dip(u) {
  if (u < 0) return 0;
  if (u < DIP_MS) return Math.sin((Math.PI / 2) * (u / DIP_MS)) ** 2;
  const t = u - DIP_MS;
  return Math.exp(-t / 170) * Math.cos(t / 110);
}
// 몸은 사람처럼 휜다. 다리는 거의 서 있고, 골반이 반대쪽으로 조금 빠지고, 허리부터 어깨까지 기울고, 머리는 거의 바로 선다.
// 세 곳이 수직에서 벗어나는 각도(도, 오른쪽이 양수). 많이 기울이라는 모션도 most를 넘지 않는다. wide: 그림의 폭 ÷ 높이
const soft = (v, most) => most * Math.tanh(v / most);
export function lean({ tilt, x, beat, solid, life }, wide) {
  const side = beat * Math.sign(life.look || 1);
  return {
    hip: soft(16 * x * wide - 0.18 * tilt + 2 * life.weight, 1.9), // 옆으로 가는 것은 발을 두고 골반에 무게를 싣는 것으로 보인다
    chest: soft(1.3 * tilt - 0.5 * life.weight + 0.9 * life.look + 0.5 * side, 7.5),
    head: soft(0.35 * solid.tip + 0.15 * tilt + 1.4 * life.look + 0.6 * life.tip + 0.6 * side, 4),
  };
}
// 바닥에서 h 높이가 옆으로 옮겨 가는 거리(그림 높이의 비율). mouth: 입의 높이. 골반과 목의 높이는 입의 높이에 대한 비율로 정하고, 꺾이는 곳 없이 잇는다
const HIP = [0.44, 0.74];
const NECK = [0.82, 0.98];
const turn = (u, [a, b]) => { const v = Math.min(1, Math.max(0, (u - a) / (b - a))); return (b - a) * (v ** 3 - v ** 4 / 2) + Math.max(0, u - b); };
const slope = (deg) => Math.tan((deg * Math.PI) / 180);
const curve = (u, hip, chest, head) => hip * Math.max(0, u) + (chest - hip) * turn(u, HIP) + (head - chest) * turn(u, NECK);
export const bend = (h, { hip, chest, head }, mouth) => mouth * curve(h / mouth, slope(hip), slope(chest), slope(head));
// 늘이고 줄이는 것과 뛰는 것. 기울이지 않는다
export function shape({ y, squash, size, nod, beat }) {
  const low = squash + Math.max(0, y) + 0.008 * beat + 0.003 * nod;
  return `translateY(${100 * Math.min(0, y)}%) scale(${size * (1 + low / 2)}, ${size * (1 - low)})`;
}

// 두 그림이 겹치는 동안 머리가 둘로 보이지 않게, 그림의 입이 to에 오도록 발을 두고 몸을 휜다. tall: 높이의 배율, push(h): 옆으로 옮길 거리
const FLOOR = 0.98;
const near = (u) => curve(u, 0.05, 1, 0.3); // 다리는 거의 그대로 둔다
export function warp(mouth, to, wide) {
  const high = FLOOR - mouth.y;
  const far = (to.x - mouth.x) * wide;
  return { tall: (FLOOR - to.y) / high, push: (h) => (far * near(h / high)) / near(1) };
}
const ease = (u) => { const v = Math.min(1, Math.max(0, u)); return v * v * (3 - 2 * v); };

export function createCharacter(box) {
  const body = document.createElement('div');
  body.className = 'body';
  box.replaceChildren(body);
  const smooth = glide(85, { hip: 100, chest: 125, head: 155 }); // 골반, 가슴, 머리의 순서로 늦게 따라온다
  let layers = new Map(); // 자세 → { el, lips, spot, ready }
  let shown = null;
  let before = null;
  let since = -1e9; // 그림을 바꾼 때
  let dipped = -1e9; // 몸을 낮추기 시작한 때
  let coming = null; // 바꾸려고 몸을 낮추는 동안의 새 자세
  let last = 0;
  let known = '';

  function layer(url, spot) {
    const el = document.createElement('div');
    el.className = 'pose';
    const img = Object.assign(new Image(), { alt: '', src: url });
    const view = document.createElement('canvas'); // img는 자리와 크기만 정하고, 보이는 것은 휘어 그린 이것이다
    const lips = document.createElement('i');
    lips.className = 'mouth';
    el.append(img, view, lips);
    const made = { el, img, view, lips, spot: spot ?? null, ready: null };
    img.decode().then(() => { made.ready = true; }, () => { made.ready = img.complete && img.naturalWidth > 0; });
    return made;
  }

  // 가로줄마다 push(h)만큼 옆으로 밀어 그린다. 화면보다 촘촘하게 그려 줄 사이의 층이 보이지 않는다
  function paint(x, push) {
    const [w, h] = [2 * x.img.clientWidth, 2 * x.img.clientHeight];
    if (!w || !h) return;
    const side = Math.ceil(w * SIDE);
    if (x.flat?.width !== w || x.flat.height !== h) {
      x.flat = Object.assign(document.createElement('canvas'), { width: w, height: h });
      const c = x.flat.getContext('2d');
      c.imageSmoothingQuality = 'high';
      c.drawImage(x.img, 0, 0, w, h);
      Object.assign(x.view, { width: w + 2 * side, height: h });
      x.drawn = '';
    }
    const rows = [];
    for (let y = 0; y < h; y += ROW) rows.push(Math.round(8 * h * push(FLOOR - (y + ROW / 2) / h)) / 8);
    const key = rows.join();
    if (x.drawn === key) return;
    x.drawn = key;
    const c = x.view.getContext('2d');
    c.clearRect(0, 0, x.view.width, h);
    for (const [i, far] of rows.entries()) c.drawImage(x.flat, 0, i * ROW, w, Math.min(ROW, h - i * ROW), side + far, i * ROW, w, Math.min(ROW, h - i * ROW));
  }

  return {
    // character: { image, mouth, poses?: { 자세: { url, mouth } } }. poses.base는 자세 그림과 같은 크기로 맞춘 원본
    set(character) {
      const poses = character?.poses ?? {};
      const next = JSON.stringify([character?.image, character?.mouth, poses]);
      if (next === known) return;
      known = next;
      if (!character?.image) { layers = new Map(); body.replaceChildren(); shown = before = coming = null; return; } // 넣은 캐릭터가 없다
      const many = Object.keys(poses).length > 0;
      layers = new Map(many ? Object.entries(poses).map(([name, p]) => [name, layer(p.url, p.mouth)]) : [['base', layer(character.image, character.mouth)]]);
      body.classList.toggle('many', many);
      body.replaceChildren(...[...layers.values()].map((x) => x.el));
      body.setAttribute('role', 'img');
      body.ariaLabel = 'AI 진행자 캐릭터';
      shown = before = coming = null;
    },
    has: (name) => layers.get(name)?.ready ?? false,
    get shown() { return shown; },
    draw(p, now) {
      const t = performance.now();
      const dt = t - last;
      last = t;
      const wait = layers.has('idle') && layers.get('idle').ready === null; // 자세 그림을 읽는 동안 원본이 먼저 비치지 않게 한다
      const want = [...(p.hold && shown ? [shown] : []), p.pose, ...(wait ? [] : ['idle', 'base', ...layers.keys()])].find((n) => layers.get(n)?.ready);
      if (!want) return;
      if (want !== shown && t - since > STAY_MS) {
        if (shown && !coming) { coming = want; dipped = t; }
      }
      if (!shown || (coming && t - dipped >= DIP_MS)) { before = shown; shown = coming ?? want; coming = null; since = t; }
      const wide = body.clientWidth / (body.clientHeight || 1);
      const v = { ...smooth({ ...lean(p, wide), y: p.y, squash: p.squash, size: p.size, beat: p.beat, nod: p.life.nod }, dt, p.speed) };
      v.squash += 0.006 * breath(now) + 0.035 * dip(t - dipped);
      if (!calm) body.style.transform = shape(v);
      const [from, to] = [layers.get(coming ? shown : before)?.spot, layers.get(coming ?? shown)?.spot];
      const w = ease((t - dipped) / (DIP_MS + IN_MS + OUT_MS));
      const face = !calm && from && to ? { x: from.x + (to.x - from.x) * w, y: from.y + (to.y - from.y) * w } : null;
      const u = t - since;
      for (const [name, x] of layers) {
        const { el, lips, spot } = x;
        const top = name === shown;
        const show = top ? (before ? Math.min(1, u / IN_MS) : 1) : name === before ? 1 - Math.min(1, Math.max(0, (u - IN_MS) / OUT_MS)) : 0;
        el.style.opacity = show;
        el.style.zIndex = top ? 1 : 0;
        if (!show) { lips.style.opacity = 0; x.flat = null; continue; } // 안 보이는 그림은 원래 그림만 둔다
        const fit = face && spot ? warp(spot, face, wide) : null;
        el.style.transform = fit ? `scaleY(${fit.tall})` : '';
        const high = FLOOR - (spot?.y ?? 0.17);
        const push = (h) => (calm ? 0 : bend(h, v, high) + (fit?.push(h) ?? 0));
        paint(x, push);
        if (!spot) { lips.style.opacity = 0; continue; }
        const w = spot.size * 100;
        lips.style.cssText = `left:${(spot.x + push(high) / wide) * 100}%;top:${spot.y * 100}%;width:${w * (1 - 0.25 * p.mouth)}%;aspect-ratio:${1 / (0.08 + 0.75 * p.mouth)};opacity:${p.mouth > 0.08 ? 1 : 0};rotate:${spot.tilt ?? 0}deg;box-shadow:0 0 0 ${spot.size < 0.05 ? 0.6 : 2}px #5a1a22`;
      }
    },
    dispose() { body.remove(); },
  };
}
