// 한마디 묶음을 2D 그림의 움직임으로 바꾼다. 화면을 모른다. 3D 진행자를 붙일 때는 이 파일만 바꾼다.
const STEP_MS = 50; // mouth 글자 하나의 길이
const wave = (t, ms) => Math.sin((2 * Math.PI * t) / ms);
const bump = (u) => (u <= 0 || u >= 1 ? 0 : Math.sin(Math.PI * u)); // 0 → 1 → 0

// 동작마다 { tilt(도), x, y(그림 높이의 비율, 위가 음수), squash } . u: 말한 정도 0~1, s: 말한 시간(ms)
const MOTIONS = {
  idle: () => ({}),
  greet: (u, s) => ({ tilt: 7 * wave(s, 700) * bump(Math.min(1, s / 2100)) }),
  show: (u, s) => ({ tilt: -5 * Math.min(1, s / 300) * (u < 1 ? 1 : 0), x: -0.04 * bump(u) }),
  nod: (u, s) => ({ y: 0.02 * Math.max(0, wave(s, 600)) * (s < 1800 ? 1 : 0) }),
  think: (u, s) => ({ tilt: 6 * Math.min(1, s / 400) * (u < 1 ? 1 : 0) }),
  bow: (u, s) => ({ squash: 0.07 * bump(s / 1200), y: 0.03 * bump(s / 1200) }),
};
const FACES = {
  neutral: () => ({}),
  relaxed: (s) => ({ tilt: 1.5 * wave(s, 3600) }),
  happy: (s) => ({ y: -0.018 * Math.abs(wave(s, 900)) }),
  surprised: (s) => ({ y: -0.06 * bump(s / 350) }),
  sad: () => ({ y: 0.012, squash: 0.015 }),
};

// say: 지금 한마디(없으면 null), now: 서버 시각(ms). mouth는 입을 벌린 정도 0~1
export function pose(say, now) {
  const out = { tilt: 0, x: 0, y: 0, squash: 0.006 * wave(now, 3800), mouth: 0, talking: false }; // 숨쉬기
  const s = say ? now - say.at : -1;
  if (s < 0 || s > say.ms + 200) return out;
  const u = Math.min(1, s / say.ms);
  for (const part of [(MOTIONS[say.motion] ?? MOTIONS.idle)(u, s), (FACES[say.face] ?? FACES.neutral)(s)]) {
    for (const [k, v] of Object.entries(part)) out[k] += v;
  }
  out.talking = u < 1;
  out.mouth = out.talking ? Number(say.mouth[Math.floor(s / STEP_MS)] ?? 0) / 9 : 0;
  return out;
}
