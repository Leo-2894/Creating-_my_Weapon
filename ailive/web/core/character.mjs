// 진행자 그림의 자리 하나. 자세 그림이 여러 장이면 겹쳐 두고 부드럽게 바꾼다. pose()가 준 값만 그린다.
import { breath, glide } from './stage.mjs';

const calm = globalThis.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
const IN_MS = 140; // 새 그림이 나타나는 시간. 다 나타난 뒤에 앞의 그림을 지워 사이에 비지 않는다
const OUT_MS = 160;

export function createCharacter(box) {
  const body = document.createElement('div');
  body.className = 'body';
  box.replaceChildren(body);
  const smooth = glide();
  let layers = new Map(); // 자세 → { el, lips, spot, ready }
  let shown = null;
  let before = null;
  let since = -1e9;
  let last = 0;
  let known = '';

  function layer(url, spot) {
    const el = document.createElement('div');
    el.className = 'pose';
    const img = Object.assign(new Image(), { alt: '', src: url });
    const lips = document.createElement('i');
    lips.className = 'mouth';
    el.append(img, lips);
    const made = { el, lips, spot: spot ?? null, ready: false };
    img.decode().then(() => { made.ready = true; }, () => { made.ready = img.complete && img.naturalWidth > 0; });
    return made;
  }

  return {
    // character: { image, mouth, poses?: { 자세: { url, mouth } } }. poses.base는 자세 그림과 같은 크기로 맞춘 원본
    set(character) {
      const poses = character?.poses ?? {};
      const next = JSON.stringify([character?.image, character?.mouth, poses]);
      if (next === known || !character?.image) return;
      known = next;
      const many = Object.keys(poses).length > 0;
      layers = new Map(many ? Object.entries(poses).map(([name, p]) => [name, layer(p.url, p.mouth)]) : [['base', layer(character.image, character.mouth)]]);
      body.classList.toggle('many', many);
      body.replaceChildren(...[...layers.values()].map((x) => x.el));
      body.setAttribute('role', 'img');
      body.ariaLabel = 'AI 진행자 캐릭터';
      shown = before = null;
    },
    has: (name) => layers.get(name)?.ready ?? false,
    get shown() { return shown; },
    draw(p, now) {
      const t = performance.now();
      const dt = t - last;
      last = t;
      const want = [p.pose, 'base', 'idle', ...layers.keys()].find((n) => layers.get(n)?.ready);
      if (!want) return;
      if (want !== shown && t - since > IN_MS + OUT_MS) { before = shown; shown = want; since = t; }
      const { tilt, x, y, squash, size } = smooth({ tilt: p.tilt, x: p.x, y: p.y, squash: p.squash, size: p.size }, dt);
      const air = 0.006 * breath(now);
      if (!calm) body.style.transform = `translate(${100 * x}%, ${100 * y}%) rotate(${tilt}deg) scale(${size * (1 + (squash + air) / 2)}, ${size * (1 - squash - air)})`;
      const u = t - since;
      for (const [name, { el, lips, spot }] of layers) {
        const top = name === shown;
        const show = top ? (before ? Math.min(1, u / IN_MS) : 1) : name === before ? 1 - Math.min(1, Math.max(0, (u - IN_MS) / OUT_MS)) : 0;
        el.style.opacity = show;
        el.style.zIndex = top ? 1 : 0;
        if (!show || !spot) { lips.style.opacity = 0; continue; }
        const w = spot.size * 100;
        lips.style.cssText = `left:${spot.x * 100}%;top:${spot.y * 100}%;width:${w * (1 - 0.25 * p.mouth)}%;aspect-ratio:${1 / (0.08 + 0.75 * p.mouth)};opacity:${p.mouth > 0.08 ? 1 : 0};rotate:${spot.tilt ?? 0}deg;box-shadow:0 0 0 ${spot.size < 0.05 ? 0.6 : 2}px #5a1a22`;
      }
    },
    dispose() { body.remove(); },
  };
}
