// 홀로그램 구체, 등록할 때 켜지는 고리, 손에서 나온 빛을 그린다. hologram.mjs가 Worker로 띄운다.
// 자리는 모두 무대 왼쪽 위에서 잰 픽셀이다.
import { TAKES } from './motion.mjs';

const FRAME_MS = 30; // 이보다 자주 그리지 않는다
const EXCITED_MS = 1400; // 실행한 뒤 이만큼 고리가 빨리 돈다
const SPARKS_MAX = 160;
const MAIN = '255 142 38';
const BRIGHT = '255 226 176';

// 구체의 고리: 반지름, 기울기 둘, 도는 빠르기. 앞의 셋은 등록할 때 한 번 성공할 때마다 하나씩 켜진다.
const RINGS = [[1.12, 0.5, 0.2, 0.5], [0.88, -1, 0.5, -0.8], [0.66, 1.1, -0.4, 1.2], [1.3, 0.15, 1.2, -0.35], [0.48, -0.4, -0.9, -1.7]];

let canvas = null;
let ctx = null;
let width = 0;
let height = 0;
let ratio = 1;
let center = [0, 0];
let calm = false; // 컴퓨터의 "움직임 줄이기"
let ending = false; // 방송 종료 확인 창이 떠 있는가
let lit = null; // 등록 중이면 켜진 고리의 수
let light = null; // 손에서 나온 빛 { t, from, to }
let excitedAt = -Infinity;
let spin = 0;
let shrink = 0; // 구체가 작아진 정도 0~1
let sparks = [];
let before = []; // 앞 화면의 손끝들
let beforeAt = 0;
let last = 0;

const dist = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);
const ease = (u) => (u <= 0 ? 0 : u >= 1 ? 1 : 1 - (1 - u) ** 3);

function line(points, alpha, w, color = MAIN) {
  ctx.beginPath();
  for (const [x, y] of points) ctx.lineTo(x, y);
  ctx.strokeStyle = `rgb(${color} / ${alpha * 0.16})`;
  ctx.lineWidth = w * 6;
  ctx.stroke();
  ctx.strokeStyle = `rgb(${color} / ${alpha})`;
  ctx.lineWidth = w;
  ctx.stroke();
}

// 기울어 도는 고리 위의 한 점. 셋째 값은 앞뒤 -1~1
function onRing(r, angle, tiltX, tiltY, R) {
  const [cx, cy] = center;
  const x = Math.cos(angle) * r;
  const flat = Math.sin(angle) * r;
  const y = flat * Math.cos(tiltX);
  const z = flat * Math.sin(tiltX);
  const depth = z * Math.cos(tiltY) - x * Math.sin(tiltY);
  const k = 4.8 / (4.8 - depth);
  return [cx + (x * Math.cos(tiltY) + z * Math.sin(tiltY)) * k * R, cy + y * k * R, depth];
}

function drawOrb(R) {
  RINGS.forEach(([r, tx, ty, speed], n) => {
    if (lit !== null && n >= TAKES) return;
    const on = lit !== null && n < lit;
    const turn = spin * speed;
    const tiltX = tx + Math.sin(spin * 0.25) * 0.2;
    const tiltY = ty + spin * 0.12;
    for (let b = 0; b < 18; b += 1) {
      if (!on && (b * 7 + n * 3) % 5 === 0) continue; // 켜진 고리는 끊기지 않는다
      const step = !on && (b + n) % 3 === 0 ? 1.09 : 1;
      const from = turn + (b * Math.PI) / 9;
      const arc = [0, 1, 2, 3, 4].map((i) => onRing(r * step, from + i * (on ? 0.0875 : 0.075), tiltX, tiltY, R));
      if (step > 1) arc.unshift(onRing(r, from, tiltX, tiltY, R));
      if (on) line(arc, 0.95, 3.5, BRIGHT);
      else line(arc, (0.55 + 0.2 * (arc[2][2] + 1)) * (lit === null ? 1 : 0.45), n === 4 ? 2.4 : 1.7);
    }
    if (lit !== null) return;
    for (let k = 0; k < 5; k += 1) { // 고리 사이로 흐르는 데이터 점
      const f = (spin * 0.35 + k / 5 + n * 0.13) % 1;
      const [x, y] = onRing(r + (0.52 - r) * f, turn + k * 1.3, tiltX, tiltY, R);
      ctx.fillStyle = `rgb(${BRIGHT} / ${0.9 * (1 - f)})`;
      ctx.fillRect(x - 1.5, y - 1.5, 3, 3);
    }
  });
  const [cx, cy] = center;
  const glow = ctx.createRadialGradient(cx, cy, 1, cx, cy, R * 0.4);
  glow.addColorStop(0, `rgb(${BRIGHT} / .95)`);
  glow.addColorStop(0.3, `rgb(${MAIN} / .5)`);
  glow.addColorStop(1, `rgb(${MAIN} / 0)`);
  ctx.fillStyle = glow;
  ctx.fillRect(cx - R, cy - R, 2 * R, 2 * R);
}

function drawFloor() {
  for (let i = -6; i <= 6; i += 1) line([[width / 2 + i * width * 0.053, height * 0.8], [width / 2 + i * width * 0.16, height]], 0.13, 0.6);
  for (const y of [0.81, 0.845, 0.89, 0.95]) line([[0, height * y], [width, height * y]], 0.1, 0.6);
}

// 손에서 빛 고리가 퍼지고, 빛줄기가 움직일 판이나 구체로 간다.
function drawLight(now) {
  const u = (now - light.t) / 450;
  if (u >= 1) { light = null; return; }
  const { from, to } = light;
  ctx.beginPath();
  ctx.arc(...from, height * (0.03 + 0.13 * ease(u)), 0, 7);
  ctx.strokeStyle = `rgb(${BRIGHT} / ${0.8 * (1 - u)})`;
  ctx.lineWidth = 2.5;
  ctx.stroke();
  const [a, b] = [ease(u * 1.6 - 0.5), ease(u * 1.6)].map((k) => from.map((v, i) => v + (to[i] - v) * k));
  line([a, b], 0.9 * (1 - u), 3, BRIGHT);
}

function paint(now = performance.now()) {
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.clearRect(0, 0, width, height);
  ctx.globalCompositeOperation = 'lighter';
  ctx.lineJoin = 'round';
  drawFloor();
  drawOrb(height * 0.2 * (1 - 0.6 * shrink));
  if (light) drawLight(now);
  for (const s of sparks) {
    ctx.fillStyle = `rgb(${s.bright ? BRIGHT : MAIN} / ${s.life})`;
    ctx.fillRect(s.x, s.y, s.size * (s.bright ? 1 : 3), s.size);
  }
}

function loop(now) {
  if (calm) return;
  requestAnimationFrame(loop);
  if (now - last < FRAME_MS || !width) return;
  const dt = Math.min(0.1, (now - last) / 1000);
  last = now;
  spin += dt * (now - excitedAt < EXCITED_MS ? 2.4 : 0.5);
  shrink += (ending - shrink) * (1 - Math.exp(-dt * 9));
  sparks = sparks.filter((s) => {
    s.x += s.vx * dt;
    s.y += s.vy * dt;
    s.life -= dt * 1.4;
    return s.life > 0;
  });
  paint(now);
}

// 움직이지 않는 화면에서는 바뀐 것이 있을 때만 한 번 그린다.
function still() {
  if (!calm || !width) return;
  shrink = Number(ending);
  paint();
}

// 손끝이 움직인 만큼 빛 조각을 낸다.
function follow(now, tips) {
  const dt = (now - beforeAt) / 1000;
  if (dt > 0 && dt < 0.2) {
    for (const tip of tips) {
      const old = before.toSorted((a, b) => dist(a[2], tip[2]) - dist(b[2], tip[2]))[0];
      if (!old || dist(old[2], tip[2]) > height * 0.3) continue; // 다른 손이다
      tip.forEach(([x, y], i) => {
        const speed = dist([x, y], old[i]) / height / dt; // 1초에 무대 높이의 몇 배
        if (speed < 0.25 || sparks.length >= SPARKS_MAX || Math.random() > speed) return;
        sparks.push({ x, y, vx: ((old[i][0] - x) / dt) * 0.12 + (Math.random() - 0.5) * 50, vy: -25 - Math.random() * 50, life: 0.9, size: 1 + Math.random() * 1.8, bright: Math.random() < 0.35 });
      });
    }
  }
  before = tips;
  beforeAt = now;
}

// 바뀐 것만 온다.
self.onmessage = ({ data }) => {
  const now = performance.now();
  if (data.tips) return follow(now, data.tips);
  if (data.surface) {
    canvas = data.surface;
    ctx = canvas.getContext('2d');
  }
  if (data.size) {
    ({ width, height, ratio, center } = data.size);
    Object.assign(canvas, { width: Math.round(width * ratio), height: Math.round(height * ratio) });
    if (width) paint(now);
  }
  if ('ending' in data) ({ ending } = data);
  if ('lit' in data) ({ lit } = data);
  if ('light' in data) {
    light = data.light && { ...data.light, t: now };
    if (light) excitedAt = now;
  }
  if ('calm' in data) {
    ({ calm } = data);
    sparks = [];
    requestAnimationFrame(loop);
  }
  still();
};
