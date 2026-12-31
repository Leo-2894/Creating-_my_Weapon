// 진행자 그림의 자리 하나. 자세 그림이 여러 장이면 겹쳐 두고 부드럽게 바꾼다. pose()가 준 값만 그린다.
import { breath, glide } from './stage.mjs';

const calm = globalThis.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
const DIP_MS = 130; // 그림을 바꾸기 전에 몸을 낮추는 시간
const IN_MS = 20; // 새 그림이 나타나는 시간(한두 장면). 다 나타난 뒤에 앞의 그림을 지워 사이에 비지 않는다. 길면 손과 머리카락이 둘로 보인다
const OUT_MS = 20;
const STAY_MS = 450; // 그림 하나를 적어도 이만큼 보인다. 짧은 몸짓은 그림을 바꾸지 않고 몸만 움직인다

// 그림이 바뀌는 앞뒤의 몸짓 -1~1. 몸을 낮추며 바꾸고, 살짝 넘치게 일어나 멈춘다. u: 낮추기 시작한 뒤의 시간(ms)
export function dip(u) {
  if (u < 0) return 0;
  if (u < DIP_MS) return Math.sin((Math.PI / 2) * (u / DIP_MS)) ** 2;
  const t = u - DIP_MS;
  return Math.exp(-t / 170) * Math.cos(t / 110);
}
// 발은 바닥에 두고 몸만 움직이는 모양. 옆으로 가는 것은 기울이기로, 내려가는 것은 낮추기로 바꾼다. wide: 그림의 폭 ÷ 높이
export function shape({ tilt, x, y, squash, size, weight, look, nod, beat }, wide) {
  const low = squash + Math.max(0, y) + 0.008 * beat + 0.003 * nod;
  const skew = -(0.6 * tilt + 1.1 * weight + 0.8 * beat * Math.sign(look || 1) + 1.5 * (Math.atan(x * wide) * 180) / Math.PI);
  return `translateY(${100 * Math.min(0, y)}%) rotate(${0.4 * tilt + 0.7 * look}deg) skewX(${skew}deg) scale(${size * (1 + low / 2)}, ${size * (1 - low)})`;
}

// 두 그림이 겹치는 동안 머리가 둘로 보이지 않게, 그림의 입이 to에 오도록 발을 두고 몸을 휜다
const FLOOR = 0.98;
export function warp(mouth, to, wide) {
  const high = FLOOR - to.y;
  return `skewX(${(-Math.atan(((to.x - mouth.x) * wide) / high) * 180) / Math.PI}deg) scaleY(${high / (FLOOR - mouth.y)})`;
}
const ease = (u) => { const v = Math.min(1, Math.max(0, u)); return v * v * (3 - 2 * v); };

export function createCharacter(box) {
  const body = document.createElement('div');
  body.className = 'body';
  box.replaceChildren(body);
  const smooth = glide(85, { beat: 40, look: 130 });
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
    const lips = document.createElement('i');
    lips.className = 'mouth';
    el.append(img, lips);
    const made = { el, lips, spot: spot ?? null, ready: null };
    img.decode().then(() => { made.ready = true; }, () => { made.ready = img.complete && img.naturalWidth > 0; });
    return made;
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
      const v = { ...smooth({ tilt: p.tilt, x: p.x, y: p.y, squash: p.squash, size: p.size, beat: p.beat, weight: p.life.weight, look: p.life.look, nod: p.life.nod }, dt, p.speed) };
      v.squash += 0.006 * breath(now) + 0.035 * dip(t - dipped);
      const wide = body.clientWidth / (body.clientHeight || 1);
      if (!calm) body.style.transform = shape(v, wide);
      const [from, to] = [layers.get(coming ? shown : before)?.spot, layers.get(coming ?? shown)?.spot];
      const w = ease((t - dipped) / (DIP_MS + IN_MS + OUT_MS));
      const face = !calm && from && to ? { x: from.x + (to.x - from.x) * w, y: from.y + (to.y - from.y) * w } : null;
      const u = t - since;
      for (const [name, { el, lips, spot }] of layers) {
        const top = name === shown;
        const show = top ? (before ? Math.min(1, u / IN_MS) : 1) : name === before ? 1 - Math.min(1, Math.max(0, (u - IN_MS) / OUT_MS)) : 0;
        el.style.opacity = show;
        el.style.zIndex = top ? 1 : 0;
        el.style.transform = face && spot ? warp(spot, face, wide) : '';
        if (!show || !spot) { lips.style.opacity = 0; continue; }
        const w = spot.size * 100;
        lips.style.cssText = `left:${spot.x * 100}%;top:${spot.y * 100}%;width:${w * (1 - 0.25 * p.mouth)}%;aspect-ratio:${1 / (0.08 + 0.75 * p.mouth)};opacity:${p.mouth > 0.08 ? 1 : 0};rotate:${spot.tilt ?? 0}deg;box-shadow:0 0 0 ${spot.size < 0.05 ? 0.6 : 2}px #5a1a22`;
      }
    },
    dispose() { body.remove(); },
  };
}
