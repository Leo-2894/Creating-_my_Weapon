// 한마디 묶음을 진행자의 움직임으로 바꾼다. 화면을 모른다. 2D(flat)와 3D(solid)가 같은 묶음을 쓴다.
const STEP_MS = 50; // mouth 글자 하나의 길이
const HOLD_MS = 900; // 말이 끝난 뒤 다음 말까지 자세를 그대로 둔다
const wave = (t, ms) => Math.sin((2 * Math.PI * t) / ms);
const bump = (u) => (u <= 0 || u >= 1 ? 0 : Math.sin(Math.PI * u)); // 0 → 1 → 0
export const SOLID = ['turn', 'bend', 'twist', 'sway', 'nod', 'look', 'tip', 'arms', 'hop'];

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
const FACES = {
  neutral: () => ({}),
  relaxed: (s) => ({ tilt: 1 * wave(s, 3600) }),
  happy: (s) => ({ y: -0.008 * Math.abs(wave(s, 900)) }),
  surprised: (s) => ({ y: -0.03 * bump(s / 350) }),
  sad: () => ({ y: 0.006 }),
};

// 지금 할 자세와 그 자세가 된 뒤의 시간(ms). 다 했으면 마지막 자세에 머문다.
export function stepAt(steps, ms) {
  let begin = 0;
  for (const [i, step] of steps.entries()) {
    if (ms < begin + step.s * 1000 || i === steps.length - 1) return { step, since: ms - begin };
    begin += step.s * 1000;
  }
  return null;
}

// say: 지금 한마디(없으면 null), now: 서버 시각(ms), has(자세): 그 자세의 그림이 있는가.
// 자세의 목표값을 돌려준다. 목표까지 부드럽게 가는 일은 glide가 한다. mouth는 입을 벌린 정도 0~1
export function pose(say, now, has = () => false) {
  const out = { pose: 'idle', tilt: 0, x: 0, y: 0, squash: 0, size: 1, mouth: 0, talking: false, face: 'neutral', solid: Object.fromEntries(SOLID.map((k) => [k, 0])) };
  const s = say ? now - say.at : -1;
  if (s < 0 || s > say.ms + HOLD_MS) return out;
  out.talking = s < say.ms;
  out.face = say.face;
  out.mouth = out.talking ? Number(say.mouth[Math.floor(s / STEP_MS)] ?? 0) / 9 : 0;
  const flat = say.moves?.flat?.length ? stepAt(say.moves.flat, s) : null;
  if (flat) {
    const { pose: name, x, y, tilt, size } = flat.step;
    Object.assign(out, { pose: name, x, y, tilt, size });
    if (!has(name)) for (const [k, v] of Object.entries(INSTEAD[name]?.(flat.since) ?? {})) out[k] += v;
  }
  for (const [k, v] of Object.entries((FACES[say.face] ?? FACES.neutral)(s))) out[k] += v;
  const solid = say.moves?.solid?.length ? stepAt(say.moves.solid, s) : null;
  if (solid) for (const k of SOLID) out.solid[k] = solid.step[k] ?? 0;
  return out;
}

// 목표값까지 부드럽게 옮긴다. 자세가 갑자기 바뀌어도 튀지 않는다. ms: 반쯤 가는 데 걸리는 정도
export function glide(ms = 85) {
  const near = {};
  const mid = {};
  return (goal, dt) => {
    const k = 1 - Math.exp(-Math.min(dt, 100) / ms);
    for (const [name, v] of Object.entries(goal)) {
      mid[name] = (mid[name] ?? v) + (v - (mid[name] ?? v)) * k;
      near[name] = (near[name] ?? v) + (mid[name] - (near[name] ?? v)) * k;
    }
    return near;
  };
}
export const breath = (now) => wave(now, 3800); // 늘 하는 숨쉬기 -1~1
