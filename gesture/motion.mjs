// 움직이는 모션을 알아보는 규칙. 카메라와 화면을 모른다: 시각(ms)과 그때 보인 손의 관절 좌표만 받는다.
// 손 하나 = 관절 21개의 [x, y]. x와 y는 같은 길이 단위여야 한다(화면 높이를 1로 본다).

// 모션을 연결할 기능. 기능을 더할 때는 이 목록과 page.mjs의 RUN에만 더한다.
export const ACTIONS = [
  { id: 'next', label: '다음 상품', talkMax: 0 }, // talkMax: 시험에서 설명 5분 동안 잘못 알아봐도 되는 수
  { id: 'chat', label: '채팅 숨기기·보이기', talkMax: 1 },
  { id: 'end', label: '방송 종료', talkMax: 1 },
];
export const labelOf = (id) => ACTIONS.find((a) => a.id === id).label;

// 여기 한 곳에서만 정한다. 길이의 단위 "손"은 화면에 보이는 손바닥 크기다. 그래서 카메라와의 거리가 달라도 같다.
export const CONFIG = Object.freeze({
  bridgeMs: 600, // 손을 이만큼까지 놓쳐도 같은 손으로 잇는다. 빠르게 움직이는 손은 모델이 자주 놓친다
  bridgeMax: 8, // 놓친 사이에 이보다(손) 멀리 옮겼으면 다른 손이거나 손을 엉뚱하게 본 것이다
  jumpMax: 2, // 손이 지나온 길을 그릴 때, 다음 화면에서 이보다(손) 멀리 있으면 다른 손이다
  lostMs: 200, // 화면이 이보다 오래 멈추면 그동안은 시험한 시간으로 세지 않고, 손이 지나온 길도 끊는다
  minMs: 250, // 모션의 길이
  maxMs: 3000,
  minSeenMs: 120, // 0.25초 모션도 화면에서 재면 이만큼까지 짧게 나온다. 움직이기 시작한 때와 멈춘 때는 화면 사이에 있다
  minExtent: 0.1, // 움직인 폭이 이보다(손) 작으면 움직이지 않은 것이다
  moveSpeed: 0.5, // 1초에 이보다(손) 빠르면 움직이는 것이다
  joinMs: 250, // 움직이다 이보다 짧게 멈칫한 것은 이어진 움직임이다
  sameMax: 0.38, // 움직인 폭에 견준 차이가 이 이하면 같은 모션이다
  sizeSlack: 0.2, // 견주기 전에 움직인 폭에 더한다(손). 주먹 쥐기처럼 작은 모션은 손의 기울기가 조금 다른 것도 비율로는 크다
  sizeMax: 1.5, // 같은 모션이면 움직인 폭이 이 배 안에서만 다르다
  shapeMax: 0.26, // 쓸 때, 손바닥을 겹쳐 놓고 견준 손 모양의 차이(손)가 이 이하여야 한다. 크게 옮기는 모션은 지나간 길만 닮아도 sameMax 안에 든다
  otherMax: 0.35, // 다른 손이 그동안 움직인 거리가 이 비율을 넘으면 모션이 아니다. 설명할 때는 두 손을 함께 움직이기 쉽다
  tempoMax: 1.7, // 같은 모션이면 걸린 시간이 이 배 안에서만 다르다
  tempoSlackMs: 80, // 견주기 전에 두 시간에 더한다. 짧은 모션은 화면 두세 개 차이도 비율로는 크다
  takeSameMax: 0.55, // 등록할 때 세 번을 서로 견주는 기준. 쓸 때(sameMax, sizeMax)보다 너그럽다
  takeSizeMax: 1.8,
  otherMin: 0.65, // 다른 기능의 모션과는 차이가 이 이상이어야 등록한다
  returnMs: 1000, // 실행한 뒤 이 안에 시작한 움직임은 손을 되돌리는 것으로 보고 끝날 때까지 넘긴다
  returnMaxMs: 2000, // 쉬지 않고 움직여도 실행한 뒤 이만큼 지나면 다시 본다
});
export const TAKES = 3; // 한 모션을 등록할 때 하는 횟수
const POSES = 24; // 모션 하나를 같은 시간 간격의 이만큼으로 줄여 비교하고 저장한다
const WARP = 3; // 비교할 때 이만큼의 칸까지 빠르기가 어긋나도 맞춰 본다
const TEMPOS = [0.65, 0.8, 1, 1.25, 1.55]; // 쓸 때는 등록한 길이의 이 배만큼씩 지나간 움직임을 견준다

const JOINTS = 21;
const PALM = [0, 5, 9, 13, 17]; // 손목과 네 손가락의 뿌리
const dist = (a, b) => Math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2);
const mean = (list) => list.reduce((sum, x) => sum + x, 0) / list.length;
const middle = (list) => [...list].sort((a, b) => a - b)[list.length >> 1];
const ratio = (a, b) => Math.max(a / b, b / a);

// ---- 비교 ----

// 두 자세(또는 두 관절 묶음)의 관절마다의 거리 평균
// 화면마다 수백 번 부르므로 배열을 새로 만들지 않는다.
function gap(a, b) {
  let sum = 0;
  for (let j = 0; j < a.length; j += 1) sum += dist(a[j], b[j]);
  return sum / a.length;
}

// 움직인 폭: 관절마다 자기 평균 자리에서 떨어진 거리의 평균. 한 방향으로 곧게 가면 간 거리의 1/4쯤이다.
const extents = new WeakMap(); // 같은 모션의 폭을 거듭 묻는다
export function extent({ poses }) {
  if (!extents.has(poses)) {
    const center = poses[0].map((_, j) => [0, 1].map((k) => mean(poses.map((pose) => pose[j][k]))));
    extents.set(poses, mean(poses.map((pose) => gap(pose, center))));
  }
  return extents.get(poses);
}

// 두 모션의 차이를 움직인 폭(과 sizeSlack)으로 나눈 값. 0이면 똑같다. 처음과 끝은 반드시 서로 맞춘다(DTW).
export function difference(a, b) {
  let row = [];
  for (let i = 0; i < POSES; i += 1) {
    const next = Array(POSES).fill(Infinity);
    for (let j = Math.max(0, i - WARP); j <= Math.min(POSES - 1, i + WARP); j += 1) {
      const d = gap(a.poses[i], b.poses[j]);
      next[j] = i + j === 0 ? 2 * d : Math.min(
        (row[j] ?? Infinity) + d,
        (next[j - 1] ?? Infinity) + d,
        (row[j - 1] ?? Infinity) + 2 * d,
      );
    }
    row = next;
  }
  return row[POSES - 1] / (2 * POSES) / (mean([extent(a), extent(b)]) + CONFIG.sizeSlack);
}

export function sameMotion(a, b, { sameMax, sizeMax } = CONFIG) {
  return ratio(a.ms + CONFIG.tempoSlackMs, b.ms + CONFIG.tempoSlackMs) <= CONFIG.tempoMax
    && ratio(extent(a), extent(b)) <= sizeMax
    && difference(a, b) <= sameMax;
}

// 손바닥 가운데를 겹쳐 놓고 견준 두 모션의 손 모양(기울기도)의 차이(손). 지나간 길은 보지 않는다.
function shapeGap(a, b) {
  const [mine, other] = [a, b].map(({ poses }) => poses.map((pose) => {
    const center = [0, 1].map((k) => mean(PALM.map((j) => pose[j][k])));
    return pose.map((p) => [p[0] - center[0], p[1] - center[1]]);
  }));
  return mean(mine.map((pose, i) => Math.min(...other.slice(Math.max(0, i - WARP), i + WARP + 1).map((x) => gap(pose, x)))));
}

// ---- 손 잇기 ----

function toFrame(t, points) {
  const size = Math.max(dist(points[0], points[5]), dist(points[0], points[9]), dist(points[0], points[17]), dist(points[5], points[17]));
  return { t, points, size, center: [0, 1].map((k) => mean(PALM.map((j) => points[j][k]))), way: 0 };
}

// 돌려주는 함수를 화면마다 부른다. 지금 이어지고 있는 손마다 화면들을 돌려준다. 화면의 way는 그 손이 지금까지 움직인 거리(손)다.
// 놓친 사이는 앞뒤 화면을 곧게 이은 것으로 본다(toSample).
export function createTracker() {
  const KEEP = CONFIG.maxMs * TEMPOS.at(-1) + CONFIG.bridgeMs;
  let tracks = [];
  return function step(t, hands) {
    tracks = tracks.filter((frames) => t - frames.at(-1).t <= CONFIG.bridgeMs);
    const fresh = new Set(hands.map((points) => toFrame(t, points)).filter((f) => f.size > 0));
    // 가까운 것끼리 먼저 잇는다. 모델이 두 손을 주는 순서는 화면마다 바뀔 수 있다. 남은 손은 빠르게 움직이느라 놓쳤던 손이다.
    const pairs = tracks.flatMap((frames) => [...fresh].map((frame) => ({ frames, frame, d: dist(frames.at(-1).center, frame.center) / frame.size })))
      .filter((p) => p.d <= CONFIG.bridgeMax)
      .sort((a, b) => a.d - b.d);
    for (const { frames, frame } of pairs) {
      const before = frames.at(-1);
      if (before.t === t || !fresh.delete(frame)) continue;
      frame.way = before.way + gap(before.points, frame.points) / frame.size;
      frames.push(frame);
    }
    for (const frame of fresh) tracks.push([frame]);
    for (const frames of tracks) while (t - frames[1]?.t > KEEP) frames.shift();
    return tracks;
  };
}

// from부터 to까지 다른 손이 움직인 거리를 이 손(frames)이 움직인 거리로 나눈 값
export function otherHand(tracks, frames, from, to) {
  const wayAt = (list, t) => list[Math.max(0, list.findLastIndex((f) => f.t <= t))].way;
  const moved = (list) => wayAt(list, to) - wayAt(list, from);
  return Math.max(0, ...tracks.filter((list) => list !== frames).map(moved)) / moved(frames);
}

// from부터 to까지의 움직임에서 화면에서의 위치와 손 크기를 없앤 것. 손가락 모양과 손의 기울기는 남는다.
function toSample(frames, from, to) {
  let i = Math.max(0, frames.findLastIndex((f) => f.t <= from));
  const size = middle(frames.slice(i).filter((f) => f.t <= to).map((f) => f.size));
  const poses = Array.from({ length: POSES }, (_, n) => {
    const t = from + ((to - from) * n) / (POSES - 1);
    while (i < frames.length - 2 && frames[i + 1].t < t) i += 1;
    const [a, b] = [frames[i], frames[i + 1]];
    const w = Math.min(1, (t - a.t) / (b.t - a.t));
    return a.points.map((p, j) => [0, 1].map((k) => p[k] + (b.points[j][k] - p[k]) * w));
  });
  const center = [0, 1].map((k) => mean(poses.map((pose) => mean(PALM.map((j) => pose[j][k])))));
  const round = (x) => Math.round(x * 1000) / 1000 + 0; // + 0: 저장하면 사라지는 -0을 0으로 만든다
  return { ms: Math.round(to - from), poses: poses.map((pose) => pose.map((p) => p.map((x, k) => round((x - center[k]) / size)))) };
}

// ---- 등록할 때: 뚜렷하게 움직인 곳 찾기 ----

// 이어진 화면에서 뚜렷하게 움직인 구간들 [{ from, to, way: 그동안 움직인 거리(손) }]
export function movesIn(frames) {
  const speeds = frames.slice(1).map((f, i) => {
    // 한 화면만 튄 것에 덜 흔들리게 앞뒤와 함께 잰다
    const a = frames.find((x) => x.t >= frames[i].t - 80);
    const b = frames.findLast((x) => x.t <= f.t + 80);
    return (b.way - a.way) / ((b.t - a.t) / 1000);
  });
  const moves = []; // 화면의 자리 [처음, 끝]
  speeds.forEach((speed, i) => {
    if (speed < CONFIG.moveSpeed) return;
    const last = moves.at(-1);
    if (last && frames[i].t - frames[last[1]].t <= CONFIG.joinMs) last[1] = i + 1;
    else moves.push([i, i + 1]);
  });
  return moves.map(([a, b]) => {
    // 앞뒤와 함께 재느라 붙은 멈춘 화면은 뗀다.
    const slow = (i) => (frames[i + 1].way - frames[i].way) / ((frames[i + 1].t - frames[i].t) / 1000) < CONFIG.moveSpeed;
    while (b - a > 1 && slow(a)) a += 1;
    while (b - a > 1 && slow(b - 1)) b -= 1;
    return { from: frames[a].t, to: frames[b].t, way: frames[b].way - frames[a].way };
  });
}

// 한 구간과 그 안의 부분들. 앞뒤로 멈추지 않으면 모션에 다른 움직임이 붙어 있으므로, 세 번에 함께 든 부분을 고를 수 있게 나눈다.
export function piecesOf(frames, { from, to }) {
  const spans = to - from <= CONFIG.maxMs ? [[from, to]] : [];
  for (const ms of [400, 600, 900, 1300, 1900, 2800]) {
    for (let at = from; at + ms <= to; at += Math.max(100, ms / 6)) spans.push([at, at + ms]);
  }
  const wayAt = (t) => frames[frames.findLastIndex((f) => f.t <= t)].way;
  return spans.map(([a, b]) => ({ from: a, way: wayAt(b) - wayAt(a), sample: toSample(frames, a, b) }))
    .filter(({ sample }) => isSample(sample));
}

// ---- 쓸 때: 방금 지나간 움직임 견주기 ----

// motions: { 기능 id: 등록한 모션 세 번 }. 돌려주는 함수를 화면마다 부른다. 멈추기를 기다리지 않는다.
// state: 'none'(손 없음) | 'moving' | 'still'
// sameMax는 기록을 다시 재는 replay.mjs만 바꿔 넣는다.
export function createRecognizer(motions, sameMax = CONFIG.sameMax) {
  const track = createTracker();
  const known = Object.entries(motions).map(([id, samples]) => ({
    id,
    samples: samples.map((sample) => ({ sample, way: sample.poses.slice(1).reduce((sum, pose, i) => sum + gap(pose, sample.poses[i]), 0) })),
  }));
  let before = -Infinity; // 앞 화면의 시각
  let firedAt = -Infinity;
  let quietUntil = -Infinity;

  // 지금 끝난 움직임이 등록한 세 번 가운데 두 번 이상과 같으면 그 가운데 값의 차이와 시작한 시각
  function compare(frames, { samples }, tracks) {
    const now = frames.at(-1);
    const near = [];
    for (const { sample, way } of samples) {
      let best = null;
      for (const tempo of TEMPOS) {
        const from = now.t - sample.ms * tempo;
        if (from <= quietUntil || from < frames[0].t) continue;
        if (now.way - frames[frames.findLastIndex((f) => f.t <= from)].way < way / 2) continue; // 가만히 있는 손은 견줄 것도 없다
        const mine = toSample(frames, from, now.t);
        if (!sameMotion(mine, sample, { sameMax, sizeMax: CONFIG.sizeMax }) || shapeGap(mine, sample) > CONFIG.shapeMax) continue;
        if (otherHand(tracks, frames, from, now.t) > CONFIG.otherMax) continue;
        const d = difference(mine, sample);
        if (!best || d < best.d) best = { d, from };
      }
      if (best) near.push(best);
    }
    return near.length * 2 > samples.length ? near.sort((a, b) => a.d - b.d)[near.length >> 1] : null;
  }

  return function step(t, hands) {
    const tracks = track(t, hands);
    const seen = tracks.filter((frames) => frames.at(-1).t === t);
    const speedOf = (frames) => {
      const from = frames.find((f) => t - f.t <= 300);
      return from.t === t ? Infinity : (frames.at(-1).way - from.way) / ((t - from.t) / 1000);
    };
    const state = !seen.length ? 'none' : seen.every((frames) => speedOf(frames) < CONFIG.moveSpeed) ? 'still' : 'moving';
    if (state === 'moving' && t > quietUntil && t - firedAt <= CONFIG.returnMaxMs && quietUntil >= before) quietUntil = t;
    before = t;
    const hits = seen.flatMap((frames) => known.map((m) => ({ id: m.id, hit: compare(frames, m, tracks) }))).filter((h) => h.hit);
    if (!hits.length) return { fired: null, startedAt: null, state };
    const { id, hit } = hits.sort((a, b) => a.hit.d - b.hit.d)[0];
    firedAt = t;
    quietUntil = t + CONFIG.returnMs;
    return { fired: id, startedAt: hit.from, state };
  };
}

// ---- 저장 ----

// 저장하는 것: 기능 이름, 모션의 길이(ms), 손바닥 크기로 나눈 관절 좌표. 영상과 사진은 다루지 않는다.
export const pack = (motions) => JSON.stringify({ version: 1, motions });

const isSample = (s) => Number.isFinite(s?.ms) && s.ms >= CONFIG.minSeenMs && s.ms <= CONFIG.maxMs
  && Array.isArray(s.poses) && s.poses.length === POSES
  && s.poses.every((pose) => Array.isArray(pose) && pose.length === JOINTS
    && pose.every((p) => Array.isArray(p) && p.length === 2 && p.every(Number.isFinite)))
  && extent(s) >= CONFIG.minExtent;

// 저장된 글을 읽는다. 저장된 것이 없으면 빈 목록, 읽을 수 없으면 오류를 낸다.
export function unpack(text) {
  if (text === null) return {};
  const data = JSON.parse(text);
  const motions = {};
  for (const { id } of ACTIONS) {
    const samples = data?.motions?.[id];
    if (samples === undefined) continue;
    if (!Array.isArray(samples) || samples.length !== TAKES || !samples.every(isSample)) throw new Error('모양이 다르다');
    motions[id] = samples;
  }
  if (data?.version !== 1 || !data.motions) throw new Error('모양이 다르다');
  return motions;
}
