// 발을 디딘 채 도는 다리(LC-131). 화면을 모른다. 디딘 발은 움직이지 않고, 몸이 많이 돌면 한 발씩 들어 옮긴다.
import { reach } from './rig.mjs';
import { STILL } from './stage.mjs';

const RAD = Math.PI / 180;
const STEP_MS = 600;
const FAR = 16; // 발과 몸의 방향이 이만큼(도) 벌어지면 발을 옮긴다
const MOST = 18; // 디딘 발에 견줘 골반이 돌 수 있는 만큼(도)
const ease = (u) => { const v = Math.min(1, Math.max(0, u)); return v * v * (3 - 2 * v); };

// 부를 때마다 두 발의 방향과 든 높이(0~1), 골반의 방향, 몸무게가 실린 쪽(-1 오른발 ~ 1 왼발)을 돌려준다. want: 몸이 향할 방향(도, 화면 오른쪽이 양수)
export function createSteps() {
  const yaw = { L: 0, R: 0 };
  let step = null; // { foot, from, to, t }
  return (want, dt, speed = 1) => {
    if (step) {
      step.t += (Math.min(dt, 100) * speed) / STEP_MS;
      if (step.t >= 1) { yaw[step.foot] = step.to; step = null; }
    }
    if (!step) {
      const lead = want > (yaw.L + yaw.R) / 2 ? 'L' : 'R'; // 도는 쪽의 발이 먼저 나간다
      const other = lead === 'L' ? 'R' : 'L';
      const foot = Math.abs(want - yaw[lead]) > FAR ? lead : Math.abs(yaw.L - yaw.R) > 3 ? (Math.abs(want - yaw.L) > Math.abs(want - yaw.R) ? 'L' : 'R') : Math.abs(want - yaw[other]) > FAR ? other : null;
      if (foot && Math.abs(want - yaw[foot]) > 1) step = { foot, from: yaw[foot], to: want, t: 0 };
    }
    const go = step ? ease((step.t - 0.35) / 0.65) : 0; // 무게를 옮긴 뒤에 발을 든다
    const feet = {};
    for (const s of ['L', 'R']) feet[s] = step?.foot === s ? { yaw: step.from + (step.to - step.from) * go, lift: Math.sin(Math.PI * go) } : { yaw: yaw[s], lift: 0 };
    const mid = (feet.L.yaw + feet.R.yaw) / 2;
    return { feet, yaw: Math.min(mid + MOST, Math.max(mid - MOST, want)), on: step ? (step.foot === 'L' ? -1 : 1) * Math.min(ease(step.t / 0.4), ease((1 - step.t) / 0.4)) : 0 };
  };
}

// 이름마다 따라가는 빠르기(ms). 허리부터 머리까지, 어깨에서 먼 곳일수록 늦게 따라온다. 힘주는 고개는 바로 움직인다
export const FOLLOW = {
  turn: 120, weight: 90, waistX: 85, waistY: 85, waistZ: 85, chestX: 115, chestY: 115, chestZ: 115, neckX: 140, neckY: 140, neckZ: 140, headX: 170, headY: 170, headZ: 170,
  arms: 150, hop: 60, beat: 40, ...Object.fromEntries(['L', 'R'].flatMap((s) => [...['x', 'y', 'z'].map((k) => [s + k, 130]), ...[0, 1, 2].map((i) => [`${s}e${i}`, 180])])),
};
// 한순간의 자세(pose가 준 값)를 마디마다의 목표 각도로 나눈다. legs: 다리로 도는가, face: 파일에 그 표정이 있는가, calm: 움직임을 줄인 화면
export function share(p, { legs, face, calm }) {
  const [s, a, g, beat] = [p.solid, calm ? STILL : p.life, face || calm ? {} : p.gesture, calm ? 0 : p.beat];
  const [bend, nod, look, tip] = [s.bend + (g.bend ?? 0), s.nod + (g.nod ?? 0) + 2.2 * a.nod, s.look + 13 * a.look, s.tip + (g.tip ?? 0) + 2.2 * a.tip];
  const turn = legs ? 0.2 * s.turn : 0; // 다리로 돌 때는 골반이 덜 돌고 허리와 가슴이 나머지를 돈다
  return {
    turn: legs ? 0.6 * s.turn : s.turn, weight: a.weight + 0.05 * s.sway,
    waistX: 0.6 * bend, waistY: turn + 0.5 * s.twist, waistZ: 0.5 * s.sway,
    chestX: 0.4 * bend, chestY: turn + 0.5 * s.twist + 2.5 * a.look, chestZ: 0.5 * s.sway,
    neckX: 0.4 * nod, neckY: 0.45 * look, neckZ: 0.45 * tip,
    headX: 0.6 * nod, headY: 0.55 * look, headZ: 0.55 * tip,
    arms: s.arms, hop: s.hop, beat,
  };
}

export const spin = ([x, y, z], deg) => { const [c, s] = [Math.cos(deg * RAD), Math.sin(deg * RAD)]; return [x * c + z * s, y, z * c - x * s]; }; // 세로축으로 돌린다
const HIGH = 0.012; // 발을 드는 높이(키의 비율). 옷이 들리지 않게 작게 한다

// 두 다리가 디딘 자리에 닿게 한다. leg: { hip, foot, up, low, off, d }는 처음 선 자세(키 1)에서 잰 것이다. off: 무릎이 나온 쪽
// joints: { L, R } 골반이 움직인 뒤 다리가 시작하는 자리. 발이 닿지 않으면 골반을 내린다. { drop, L: { upper, fore }, R }
export function plant(legs, joints, feet) {
  const spots = Object.fromEntries(['L', 'R'].map((s) => { const p = spin(legs[s].foot, feet[s].yaw); p[1] += HIGH * feet[s].lift + (feet[s].up ?? 0); return [s, p]; }));
  const most = (s) => Math.max(0.998, legs[s].d / (legs[s].up + legs[s].low));
  const drop = Math.min(0, ...['L', 'R'].map((s) => {
    const wide = Math.hypot(joints[s][0] - spots[s][0], joints[s][2] - spots[s][2]);
    return spots[s][1] + Math.sqrt(Math.max(0, (most(s) * (legs[s].up + legs[s].low)) ** 2 - wide ** 2)) - joints[s][1];
  }));
  const out = { drop };
  for (const s of ['L', 'R']) {
    const { up, low, off, d } = legs[s];
    const t = spots[s].map((v, i) => v - joints[s][i] - (i === 1 ? drop : 0));
    const front = Math.max(0, (30 * (d - Math.hypot(...t))) / (up + low)); // 더 굽힐수록 무릎은 앞으로 나온다
    out[s] = reach(t, up, low, spin([off[0], off[1], off[2] + front], feet[s].yaw), most(s));
  }
  return out;
}
