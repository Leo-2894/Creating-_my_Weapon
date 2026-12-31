// 홀로그램을 그린다: 카메라가 꺼져 있으면 가운데 구체, 켜져 있으면 손과 손의 빛. hologram.mjs가 Worker로 띄운다.
// 자리는 모두 무대 왼쪽 위에서 잰 픽셀이고, "손"은 화면에 보이는 손바닥 크기다.
import { CONFIG, TAKES } from './motion.mjs';
import { createTrails } from './overlay.mjs';
import { toScreen } from './hologram.mjs';

const FRAME_MS = 15; // 이보다 자주 그리지 않는다
const EXCITED_MS = 1400; // 실행한 뒤 이만큼 고리가 빨리 돈다
const BURST_MS = 800; // 실행할 때 손에서 터지는 빛
// 손이 1초에 이만큼(손) 움직이면 빛이 살아나기 시작하고, 뒤의 값에서 가장 밝다.
// 사용자의 손 기록에서 평소 설명은 가운데 값이 1.5, 넷에 셋이 3 아래였고, 모션은 6~8까지 갔다.
const LIVELY = [2.5, 7];
const SPARKS_MAX = 420;
const MAIN = '255 142 38';
const BRIGHT = '255 226 176';

const TIPS = [4, 8, 12, 16, 20];
const PALM = [0, 5, 9, 13, 17];
const BONES = [[0, 1, 2, 3, 4], [0, 5, 6, 7, 8], [9, 10, 11, 12], [13, 14, 15, 16], [0, 17, 18, 19, 20], [5, 9, 13, 17]];

// 고리: 반지름, 기울기 둘, 도는 빠르기
const ORB = [[1.12, 0.5, 0.2, 0.5], [0.88, -1, 0.5, -0.8], [0.66, 1.1, -0.4, 1.2], [1.3, 0.15, 1.2, -0.35], [0.48, -0.4, -0.9, -1.7]];
const AROUND = [[1.55, 0.5, 0.35, 0.9], [2, -0.75, 0.3, -0.7], [2.45, 0.3, -0.7, 0.5]]; // 손바닥 둘레. 등록할 때 한 번 성공할 때마다 하나씩 켜진다

let canvas = null;
let ctx = null;
let width = 0;
let height = 0;
let ratio = 1;
let pad = 0; // 빛이 뚝 잘리지 않게 무대의 양옆으로 더 그리는 너비
let center = [0, 0];
let view = null; // 영상이 놓인 상자
let calm = false; // 컴퓨터의 "움직임 줄이기"
let camera = false; // 켜져 있으면 구체를 그리지 않는다
let ending = false; // 방송 종료 확인 창이 떠 있는가
let lit = null; // 등록 중이면 켜진 고리의 수
let burst = null; // 실행할 때의 빛 { t, from, to }
let excitedAt = -Infinity;
let spin = 0;
let shrink = 0; // 구체가 작아진 정도 0~1
let shown = 1; // 구체가 보이는 정도 0~1
let sparks = [];
let hands = []; // { trail, size, palm, live: 빛이 살아난 정도 0~1 }
let step = createTrails(true);
let last = 0;

const dist = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);
const mix = (a, b, u) => [a[0] + (b[0] - a[0]) * u, a[1] + (b[1] - a[1]) * u];
const clamp = (u) => Math.max(0, Math.min(1, u));
const ease = (u) => 1 - (1 - clamp(u)) ** 3;
const ink = (color, alpha) => `rgb(${color} / ${alpha})`;

function stroke(color, alpha, w) {
  ctx.strokeStyle = ink(color, alpha);
  ctx.lineWidth = w;
  ctx.stroke();
}

function line(points, alpha, w, color = MAIN) {
  ctx.beginPath();
  for (const [x, y] of points) ctx.lineTo(x, y);
  stroke(color, alpha * 0.16, w * 6);
  stroke(color, alpha, w);
}

// ---- 고리 ----

// 기울어 도는 고리 위의 한 점. 셋째 값은 앞뒤 -1~1
function onRing([cx, cy], r, angle, tiltX, tiltY, R) {
  const x = Math.cos(angle) * r;
  const flat = Math.sin(angle) * r;
  const y = flat * Math.cos(tiltX);
  const z = flat * Math.sin(tiltX);
  const depth = z * Math.cos(tiltY) - x * Math.sin(tiltY);
  const k = 4.8 / (4.8 - depth);
  return [cx + (x * Math.cos(tiltY) + z * Math.sin(tiltY)) * k * R, cy + y * k * R, depth];
}

const tiltOf = ([, tx, ty]) => [tx + Math.sin(spin * 0.25) * 0.2, ty + spin * 0.12];

// 회로처럼 각지고 끊긴 고리. on이면 끊기지 않은 밝은 고리
function drawRing(at, ring, n, R, alpha, w, on = false) {
  const [r, , , speed] = ring;
  const [tiltX, tiltY] = tiltOf(ring);
  for (let b = 0; b < 18; b += 1) {
    if (!on && (b * 7 + n * 3) % 5 === 0) continue;
    const jut = !on && (b + n) % 3 === 0 ? 1.09 : 1;
    const from = spin * speed + (b * Math.PI) / 9;
    const arc = [0, 1, 2, 3, 4].map((i) => onRing(at, r * jut, from + i * (on ? 0.0875 : 0.075), tiltX, tiltY, R));
    if (jut > 1) arc.unshift(onRing(at, r, from, tiltX, tiltY, R));
    line(arc, on ? alpha : alpha * (0.72 + 0.28 * arc[2][2] / r), w, on ? BRIGHT : MAIN);
  }
}

function glow([x, y], R, alpha) {
  const light = ctx.createRadialGradient(x, y, 1, x, y, R);
  light.addColorStop(0, ink(BRIGHT, alpha));
  light.addColorStop(0.3, ink(MAIN, alpha * 0.5));
  light.addColorStop(1, ink(MAIN, 0));
  ctx.fillStyle = light;
  ctx.fillRect(x - R, y - R, 2 * R, 2 * R);
}

function drawOrb(R) {
  ORB.forEach((ring, n) => {
    drawRing(center, ring, n, R, 0.75, n === 4 ? 2.4 : 1.7);
    for (let k = 0; k < 5; k += 1) { // 고리 사이로 흐르는 데이터 점
      const f = (spin * 0.35 + k / 5 + n * 0.13) % 1;
      const [x, y] = onRing(center, ring[0] + (0.52 - ring[0]) * f, spin * ring[3] + k * 1.3, ...tiltOf(ring), R);
      ctx.fillStyle = ink(BRIGHT, 0.9 * (1 - f));
      ctx.fillRect(x - 1.5, y - 1.5, 3, 3);
    }
  });
  glow(center, R * 0.4, 0.95);
}

function drawFloor() {
  for (let i = -6; i <= 6; i += 1) line([[width / 2 + i * width * 0.053, height * 0.8], [width / 2 + i * width * 0.16, height]], 0.13, 0.6);
  for (const y of [0.81, 0.845, 0.89, 0.95]) line([[0, height * y], [width, height * y]], 0.1, 0.6);
}

// ---- 손 ----

// 다섯 손끝의 빛 꼬리. 빠를수록 길고 굵고 밝다. 놓친 손의 꼬리는 0.2초 동안 스러진다.
function drawTails({ trail, size, live }, now) {
  const lost = clamp((now - trail.at(-1).t) / CONFIG.lostMs);
  const span = 200 + 700 * live;
  const path = trail.filter((p) => now - p.t < span);
  if (live < 0.03 || path.length < 3) return;
  for (const j of TIPS) {
    for (let i = 1; i < path.length; i += 1) {
      const [a, b, c] = [path[Math.max(0, i - 2)], path[i - 1], path[i]].map((p) => p.points[j]);
      const u = 1 - (now - path[i].t) / span; // 0: 꼬리 끝, 1: 손끝
      if (u <= 0) continue;
      ctx.beginPath();
      ctx.moveTo(...(i === 1 ? b : mix(a, b, 0.5)));
      ctx.quadraticCurveTo(...b, ...(i === path.length - 1 ? c : mix(b, c, 0.5)));
      const alpha = live * u ** 1.4 * (1 - lost);
      const w = size * (0.05 + 0.2 * live) * u;
      stroke(MAIN, alpha * 0.3, w * 2.6);
      stroke(MAIN, alpha * 0.75, w);
      stroke(BRIGHT, alpha, w * 0.35);
    }
  }
}

// 겹선으로 된 손, 밝은 마디, 손바닥 둘레의 고리. 멈춘 손은 은은하고 움직이면 밝아진다.
function drawHand({ trail, size, palm, live }) {
  const { points } = trail.at(-1);
  glow(palm, size * (1.1 + 1.2 * live), 0.16 + 0.45 * live);

  ctx.beginPath();
  for (const j of PALM) ctx.lineTo(...points[j]);
  ctx.fillStyle = ink(MAIN, 0.12 + 0.14 * live);
  ctx.fill();

  ctx.beginPath();
  for (const bone of BONES) for (const [i, j] of bone.entries()) (i ? ctx.lineTo(...points[j]) : ctx.moveTo(...points[j]));
  stroke(MAIN, 0.14 + 0.2 * live, size * (0.2 + 0.14 * live));
  ctx.beginPath();
  const gap = size * 0.045;
  for (const bone of BONES) {
    for (let i = 1; i < bone.length; i += 1) {
      const [a, b] = [points[bone[i - 1]], points[bone[i]]];
      const long = dist(a, b) || 1;
      const side = [(-(b[1] - a[1]) / long) * gap, ((b[0] - a[0]) / long) * gap];
      const [p, q] = [mix(a, b, 0.14), mix(a, b, 0.86)]; // 마디의 동그라미에 닿지 않게 띄운다
      for (const k of [1, -1]) {
        ctx.moveTo(p[0] + side[0] * k, p[1] + side[1] * k);
        ctx.lineTo(q[0] + side[0] * k, q[1] + side[1] * k);
      }
    }
  }
  stroke(BRIGHT, 0.6 + 0.4 * live, Math.max(1.2, size * 0.018));

  ctx.beginPath();
  for (const [j, [x, y]] of points.entries()) {
    const r = size * (TIPS.includes(j) ? 0.085 + 0.05 * live : 0.05);
    ctx.moveTo(x + r, y);
    ctx.arc(x, y, r, 0, 7);
  }
  stroke(MAIN, 0.75 + 0.25 * live, Math.max(1.2, size * 0.02));
  ctx.beginPath();
  for (const [x, y] of points) {
    const r = size * (0.022 + 0.02 * live);
    ctx.moveTo(x + r, y);
    ctx.arc(x, y, r, 0, 7);
  }
  ctx.fillStyle = ink(BRIGHT, 0.95);
  ctx.fill();

  const R = size * (0.92 + 0.22 * live);
  AROUND.forEach((ring, n) => {
    const on = lit !== null && n < lit;
    const alpha = on ? 0.95 : lit !== null ? 0.3 : n === 0 ? 0.32 + 0.6 * live : 0.9 * clamp(live * 1.6 - 0.3 * n);
    if (alpha < 0.03) return;
    drawRing(palm, ring, n, R, alpha, on ? 3.5 : 1.3 + 1.6 * live, on);
    if (on || calm) return;
    for (let k = 0; k < 3; k += 1) { // 고리를 따라 도는 데이터 점
      const [x, y] = onRing(palm, ring[0], spin * ring[3] * 1.8 + k * 2.1, ...tiltOf(ring), R);
      const s = 3 + 4 * live;
      ctx.fillStyle = ink(BRIGHT, alpha);
      ctx.fillRect(x - s / 2, y - s / 2, s, s);
    }
  });
}

// 움직이지 않는 화면에서는 손이 지나온 길을 가는 선 하나로만 보여 준다.
function drawPath({ trail }) {
  for (let i = 1; i < trail.length; i += 1) line([trail[i - 1].at, trail[i].at], 0.8 * (1 - trail[i].age), 2);
}

// ---- 빛 조각 ----

function addSpark(at, angle, speed, life) {
  if (sparks.length >= SPARKS_MAX) return;
  const kind = Math.random();
  sparks.push({
    x: at[0], y: at[1], vx: Math.cos(angle) * speed, vy: Math.sin(angle) * speed, life, fade: 1 / life,
    size: (2 + Math.random() ** 2 * 9) * (height / 560),
    color: Math.random() < 0.45 ? BRIGHT : MAIN,
    text: kind < 0.14 ? '01'[Math.floor(Math.random() * 2)] : null, // 데이터 숫자
    streak: kind > 0.62, // 날아가는 쪽으로 늘어난 조각
  });
}

function drawSparks() {
  for (const s of sparks) {
    const alpha = clamp(s.life * s.fade * 1.4);
    if (s.streak) {
      ctx.beginPath();
      ctx.moveTo(s.x, s.y);
      ctx.lineTo(s.x - s.vx * 0.09, s.y - s.vy * 0.09);
      stroke(s.color, alpha, Math.max(1.2, s.size * 0.4));
    } else {
      ctx.fillStyle = ink(s.color, alpha);
      if (s.text) ctx.fillText(s.text, s.x, s.y);
      else ctx.fillRect(s.x - s.size / 2, s.y - s.size / 2, s.size, s.size);
    }
  }
}

function moveSparks(dt) {
  for (const { trail, live } of hands) {
    if (live < 0.08 || trail.length < 2) continue;
    const [a, b] = [trail.at(-2).points, trail.at(-1).points];
    for (let n = 320 * live * dt + Math.random(); n >= 1; n -= 1) {
      const j = TIPS[Math.floor(Math.random() * TIPS.length)];
      const back = Math.atan2(a[j][1] - b[j][1], a[j][0] - b[j][0]); // 손이 지나온 쪽으로 흩어진다
      addSpark(mix(a[j], b[j], Math.random()), back + (Math.random() - 0.5) * 1.8, height * (0.05 + Math.random() * 0.35 * live), 0.5 + Math.random() * 0.7);
    }
  }
  sparks = sparks.filter((s) => {
    s.x += s.vx * dt;
    s.y += s.vy * dt;
    s.vx *= 1 - 1.6 * dt;
    s.vy = s.vy * (1 - 1.6 * dt) + height * 0.06 * dt;
    s.life -= dt;
    return s.life > 0;
  });
}

// ---- 실행할 때의 빛 ----

// 손에서 고리와 빛살이 한 번 크게 퍼지고, 빛줄기가 움직일 판으로 간다. 한 번 밝아졌다가 스러지기만 한다.
function drawBurst(now) {
  const u = (now - burst.t) / BURST_MS;
  if (u >= 1) { burst = null; return; }
  const { from, to } = burst;
  glow(from, height * (0.16 + 0.22 * ease(u)), 0.9 * (1 - u) ** 2);
  for (let k = 0; k < 3; k += 1) {
    const v = u * 1.3 - k * 0.15;
    if (v <= 0 || v >= 1) continue;
    ctx.beginPath();
    ctx.arc(...from, height * (0.05 + (0.44 - 0.08 * k) * ease(v)), 0, 7);
    if (k === 1) ctx.setLineDash([height * 0.05, height * 0.02]);
    stroke(MAIN, 0.3 * (1 - v), 16 * (1 - v) + 4);
    stroke(BRIGHT, 0.95 * (1 - v), 5 * (1 - v) + 1);
    ctx.setLineDash([]);
  }
  ctx.beginPath();
  for (let k = 0; k < 30; k += 1) {
    const angle = (k / 30) * 2 * Math.PI + (k % 3) * 0.05;
    const long = 0.6 + ((k * 7) % 5) * 0.1;
    const [a, b] = [0.12 + 0.3 * ease(u), 0.12 + 0.38 * ease(u * 1.5)].map((r) => r * long * height);
    ctx.moveTo(from[0] + Math.cos(angle) * a, from[1] + Math.sin(angle) * a);
    ctx.lineTo(from[0] + Math.cos(angle) * b, from[1] + Math.sin(angle) * b);
  }
  stroke(BRIGHT, 0.85 * (1 - u), 2.5);
  line([mix(from, to, ease(u * 2 - 0.5)), mix(from, to, ease(u * 2))], 1 - u, 5, BRIGHT);
}

// ---- 화면 하나 ----

function paint(now) {
  ctx.setTransform(ratio, 0, 0, ratio, pad * ratio, 0);
  ctx.clearRect(-pad, 0, width + 2 * pad, height);
  ctx.globalCompositeOperation = 'lighter';
  ctx.lineJoin = 'round';
  ctx.font = `700 ${Math.round(height * 0.028)}px monospace`;
  drawFloor();
  if (shown > 0.01) {
    ctx.globalAlpha = shown;
    drawOrb(height * 0.2 * (1 - 0.6 * shrink));
    ctx.globalAlpha = 1;
  }
  for (const hand of hands) (calm ? drawPath(hand) : drawTails(hand, now));
  for (const hand of hands) if (hand.seen) drawHand(hand);
  drawSparks();
  if (burst) drawBurst(now);
}

function loop(now) {
  if (calm) return;
  requestAnimationFrame(loop);
  if (now - last < FRAME_MS || !width) return;
  const dt = Math.min(0.1, (now - last) / 1000);
  last = now;
  const live = Math.max(0, ...hands.map((hand) => hand.live));
  spin += dt * (now - excitedAt < EXCITED_MS ? 3 : 0.5 + 3 * live);
  shrink += (ending - shrink) * (1 - Math.exp(-dt * 9));
  shown += (!camera - shown) * (1 - Math.exp(-dt * 9));
  moveSparks(dt);
  paint(now);
}

// 움직이지 않는 화면에서는 바뀐 것이 있을 때만 한 번 그린다.
function still(now) {
  if (!calm || !width) return;
  shrink = Number(ending);
  shown = Number(!camera);
  paint(now);
}

// 보이는 손을 받는다. 손 좌표는 motion.mjs와 같다.
function follow(now, seen, wide) {
  const placed = seen.map((points) => points.map((p) => toScreen(p, wide, view)));
  hands = step(now, placed).map((trail) => {
    const { t, points } = trail.at(-1);
    const size = Math.max(dist(points[0], points[9]), dist(points[5], points[17]), 1);
    // 손끝과 손목이 방금 0.25초 동안 움직인 빠르기
    const recent = trail.filter((p) => t - p.t <= 250);
    const way = recent.slice(1).reduce((sum, p, i) => sum + [...TIPS, 0].reduce((s, j) => s + dist(p.points[j], recent[i].points[j]), 0) / 6, 0);
    const speed = recent.length < 3 ? 0 : way / size / ((t - recent[0].t) / 1000);
    return {
      trail, size, seen: t === now,
      palm: PALM.reduce((sum, j) => [sum[0] + points[j][0] / 5, sum[1] + points[j][1] / 5], [0, 0]),
      live: calm ? 0 : clamp((speed - LIVELY[0]) / (LIVELY[1] - LIVELY[0])),
    };
  });
}

// 바뀐 것만 온다.
self.onmessage = ({ data }) => {
  const now = performance.now();
  if (data.surface) {
    canvas = data.surface;
    ctx = canvas.getContext('2d');
  }
  if (data.size) {
    ({ width, height, ratio, pad, center, view } = data.size);
    Object.assign(canvas, { width: Math.round((width + 2 * pad) * ratio), height: Math.round(height * ratio) });
    if (width) paint(now);
  }
  if ('camera' in data) {
    ({ camera } = data);
    hands = [];
    step = createTrails(true);
  }
  if (data.hands && view) follow(now, data.hands, data.wide);
  if ('ending' in data) ({ ending } = data);
  if ('lit' in data) ({ lit } = data);
  if ('light' in data) {
    burst = data.light && { ...data.light, t: now };
    if (burst) {
      excitedAt = now;
      for (let k = 0; k < 110; k += 1) addSpark(burst.from, Math.random() * 2 * Math.PI, height * (0.2 + Math.random() * 0.9), 0.4 + Math.random() * 0.7);
    }
  }
  if ('calm' in data) {
    ({ calm } = data);
    sparks = [];
    requestAnimationFrame(loop);
  }
  still(now);
};
