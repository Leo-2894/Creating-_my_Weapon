// 한마디 묶음을 진행자의 움직임으로 바꾼다. 화면을 모른다. 2D(flat)와 3D(solid)가 같은 묶음을 쓴다.
const STEP_MS = 50; // mouth 글자 하나의 길이
const HOLD_MS = 900; // 말이 끝난 뒤 다음 말까지 자세를 그대로 둔다
const wave = (t, ms) => Math.sin((2 * Math.PI * t) / ms);
const bump = (u) => (u <= 0 || u >= 1 ? 0 : Math.sin(Math.PI * u)); // 0 → 1 → 0
const ease = (u) => { const v = Math.min(1, Math.max(0, u)); return v * v * (3 - 2 * v); };
export const STYLE = { speed: 1, size: 1, rest: 1 }; // 움직임의 성격: 빠르기, 크기, 쉬는 길이(배)
export const STILL = { weight: 0, look: 0, tip: 0, nod: 0 };
export const SOLID = ['turn', 'bend', 'twist', 'sway', 'nod', 'look', 'tip', 'arms', 'hop'];

// 더 있으면 좋은 자세의 그림이 없을 때 대신할 자세. 3D는 언제나 이것을 쓴다
const CLOSE = { open: 'surprised', laugh: 'nod', shy: 'nod', listen: 'think', right: 'talk', cheer: 'surprised' };
// 자세 그림이 없을 때 기본 그림을 이렇게 기울인다. s: 그 자세로 있은 시간(ms)
const INSTEAD = {
  talk: () => ({}),
  greet: (s) => ({ tilt: 7 * wave(s, 700) * bump(Math.min(1, s / 2100)) }),
  show: (s) => ({ tilt: -5 * Math.min(1, s / 300), x: -0.02 }),
  nod: (s) => ({ y: 0.02 * Math.max(0, wave(s, 600)) * (s < 1800 ? 1 : 0) }),
  think: (s) => ({ tilt: 6 * Math.min(1, s / 400) }),
  bow: (s) => ({ squash: 0.07 * bump(s / 1200), y: 0.03 * bump(s / 1200) }),
  surprised: (s) => ({ y: -0.06 * bump(s / 350) }),
  sorry: () => ({ y: 0.012, squash: 0.015, tilt: 3 }),
};
// 표정이 없는 3D는 고개와 몸짓으로 감정을 보인다(도)
const GESTURES = {
  happy: (s) => ({ nod: -2, bend: -1.5, tip: 3 * wave(s, 1800) }),
  relaxed: (s) => ({ tip: 2.5 * wave(s, 3600) }),
  surprised: (s) => ({ nod: -7 * bump(s / 900), bend: -3.5 * bump(s / 900) }),
  sad: () => ({ nod: 6, bend: 3, tip: 3 }),
};
const FACES = {
  neutral: () => ({}),
  relaxed: (s) => ({ tilt: 1 * wave(s, 3600) }),
  happy: (s) => ({ y: -0.008 * Math.abs(wave(s, 900)) }),
  surprised: (s) => ({ y: -0.03 * bump(s / 350) }),
  sad: () => ({ y: 0.006 }),
};

// 2D: 새 말을 시작하면 시선과 고개가 먼저 반응하고, 자세 그림은 그 뒤에 바뀐다. 상황 → 먼저 가는 쪽(tilt와 x는 음수면 상품 쪽, 양수면 채팅 쪽)
const LEAD_MS = 200;
const AT_GOODS = { tilt: -3.5, x: -0.02 };
const AT_CHAT = { tilt: 3.5, x: 0.015 };
const NOD = { y: 0.016 };
const PONDER = { tilt: 5, y: -0.01 };
const FIRST = {
  greet: NOD, thanks: NOD, comfort: NOD, quiet: NOD, close: NOD, soldout: NOD,
  intro: AT_GOODS, price: AT_GOODS, low: AT_GOODS, detail: AT_GOODS, view: AT_GOODS, notice: AT_GOODS, back: AT_GOODS, next: AT_GOODS,
  welcome: AT_CHAT, answer: AT_CHAT, chat: AT_CHAT, ask: AT_CHAT, pricey: AT_CHAT,
  unknown: PONDER, scene: PONDER, choose: PONDER, joke: { tilt: 5 }, laugh: { y: -0.016 }, praise: { tilt: -5, y: 0.012 },
};
const LOOSE = ['joke', 'laugh', 'praise']; // 작게 움직이는 캐릭터도 이때는 보통만큼 움직인다

// 말에 힘이 들어가는 때(ms)들. 입이 크게 벌어지는 곳에서 고른다
const known = new WeakMap();
export function accents(say) {
  if (known.has(say)) return known.get(say);
  const v = [...say.mouth].map(Number);
  const mean = (a, b) => { const part = v.slice(Math.max(0, a), b); return part.reduce((x, y) => x + y, 0) / part.length; };
  const near = v.map((_, i) => mean(i - 1, i + 2));
  const out = [];
  for (let i = 0; i < v.length; i += 1) {
    if (near[i] > mean(i - 12, i + 13) + 0.8 && near[i] >= Math.max(...near.slice(Math.max(0, i - 6), i + 7)) && !(i * STEP_MS - out.at(-1) < 600)) out.push(i * STEP_MS);
  }
  known.set(say, out);
  return out;
}

// 쉴 때의 움직임 -1~1. 무게를 두 발에 번갈아 싣고, 상품(-)과 채팅(+) 쪽을 번갈아 본다. 시각으로 정하므로 모든 화면이 같다
const LOOKS = [-1, 0, 0.8, -0.9, 0.7, 0];
const dice = (n) => { const x = Math.sin(n * 12.9898) * 43758.5453; return x - Math.floor(x); };
function shift(now, ms, value) {
  const n = Math.floor(now / ms);
  const from = value(n - 1);
  return from + (value(n) - from) * ease((now / ms - n) / Math.max(0.55, 1 - 1000 / ms)); // 1초까지만 머문다
}
export function life(now, { speed, size, rest } = STYLE) {
  const ms = Math.min(3300, (1000 * (0.9 + rest)) / speed); // 느긋한 캐릭터도 굳어 보이지는 않게 한다
  return {
    weight: size * shift(now, ms, (n) => (n % 2 ? 1 : -1) * (0.55 + 0.45 * dice(n % 997))),
    look: size * shift(now + 700, 1.3 * ms, (n) => LOOKS.at(n % LOOKS.length) * (0.7 + 0.3 * dice(n % 991))),
    tip: size * wave(now, 5300), nod: size * (0.6 * wave(now, 4100) + 0.4 * wave(now, 2700)),
  };
}

// 지금 할 자세와 그 자세가 된 뒤의 시간(ms). 다 했으면 마지막 자세에 머문다.
export function stepAt(steps, ms) {
  let begin = 0;
  for (const [i, step] of steps.entries()) {
    if (ms < begin + step.s * 1000 || i === steps.length - 1) return { step, since: ms - begin, over: Math.max(0, ms - begin - step.s * 1000) };
    begin += step.s * 1000;
  }
  return null;
}

// say: 지금 한마디(없으면 null), now: 서버 시각(ms), has(자세): 그 자세의 그림이 있는가, style: 움직임의 성격.
// 자세의 목표값을 돌려준다. 목표까지 부드럽게 가는 일은 glide가 한다. mouth는 입을 벌린 정도 0~1
export function pose(say, now, has = () => false, style = STYLE) {
  const out = { pose: 'idle', tilt: 0, x: 0, y: 0, squash: 0, size: 1, mouth: 0, talking: false, hold: false, face: 'neutral', beat: 0, life: life(now, style), gesture: {}, speed: style.speed, solid: Object.fromEntries(SOLID.map((k) => [k, 0])) };
  const s = say ? now - say.at : -1;
  if (s < 0 || s > say.ms + HOLD_MS) return out;
  out.talking = s < say.ms;
  out.face = say.face;
  out.mouth = out.talking ? Number(say.mouth[Math.floor(s / STEP_MS)] ?? 0) / 9 : 0;
  if (out.talking) for (const t of accents(say)) out.beat = Math.max(out.beat, bump(((s - t + 140) / 460)) * style.size); // 조금 먼저 움직이기 시작한다
  out.gesture = GESTURES[say.face]?.(s) ?? {};
  const rest = (x) => 1 - 0.5 * ease(x.over / 1200); // 다 한 자세는 반쯤 풀고 작은 움직임을 이어 간다
  const lively = (x) => { const k = 0.45 + 0.4 * ease(x.over / 800); for (const [n, v] of Object.entries(out.life)) out.life[n] = v * k; };
  const flat = say.moves?.flat?.length ? stepAt(say.moves.flat, s * style.speed) : null;
  if (flat) {
    const { pose: want, x, y, tilt, size } = flat.step;
    const name = has(want) ? want : CLOSE[want] ?? want;
    const big = LOOSE.includes(say.when) ? Math.max(1, style.size) : style.size;
    const k = big * rest(flat);
    Object.assign(out, { pose: name, x: x * k, y: y * k, tilt: tilt * k, size: 1 + (size - 1) * k });
    lively(flat);
    if (!has(name)) for (const [k, v] of Object.entries(INSTEAD[name]?.(flat.since) ?? {})) out[k] += v * big;
    for (const [k, v] of Object.entries(FIRST[say.when] ?? {})) out[k] += v * bump(s / 800) * big;
    out.hold = s < LEAD_MS;
  }
  for (const [k, v] of Object.entries((FACES[say.face] ?? FACES.neutral)(s))) out[k] += v;
  const solid = say.moves?.solid?.length ? stepAt(say.moves.solid, s * style.speed) : null;
  if (solid) for (const k of SOLID) out.solid[k] = (solid.step[k] ?? 0) * style.size * rest(solid);
  return out;
}

// 목표값까지 부드럽게 옮긴다. 자세가 갑자기 바뀌어도 튀지 않는다. ms: 반쯤 가는 데 걸리는 정도
// each: 이름마다 다른 ms. 몸의 끝으로 갈수록 늦게 따라오게 할 때 쓴다
export function glide(ms = 85, each = {}) {
  const near = {};
  const mid = {};
  return (goal, dt, speed = 1) => {
    for (const [name, v] of Object.entries(goal)) {
      const k = 1 - Math.exp((-Math.min(dt, 100) * speed) / (each[name] ?? ms));
      mid[name] = (mid[name] ?? v) + (v - (mid[name] ?? v)) * k;
      near[name] = (near[name] ?? v) + (mid[name] - (near[name] ?? v)) * k;
    }
    return near;
  };
}
export const breath = (now) => wave(now, 3800); // 늘 하는 숨쉬기 -1~1
