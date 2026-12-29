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
  stillMs: 300, // 이만큼 멈춰야 모션의 앞과 뒤로 본다
  stillMove: 0.11, // 그동안 손 전체가 이만큼(손)까지 흘러도 멈춘 것이다
  stillShake: 0.2, // 그동안 관절이 저마다 이만큼(손)까지 떨려도 멈춘 것이다
  stillMiss: 0.15, // 그동안 본 화면 가운데 이 비율까지는 손을 엉뚱하게 봐도 넘긴다
  slowMax: 0.4, // 멈춘 것으로 본 동안 이보다(손) 멀리 옮겼으면, 너무 느려서 못 본 모션이 있었던 것이다
  lostMs: 200, // 손이 이보다 오래 안 보이면 모션이 끊긴 것이다
  jumpMax: 2, // 다음 화면에서 이보다(손) 멀리 있으면 다른 손이다
  minMs: 250, // 모션의 길이
  maxMs: 3000,
  minSeenMs: 120, // 0.25초 모션도 화면에서 재면 이만큼까지 짧게 나온다. 움직이기 시작한 때와 멈춘 때는 화면 사이에 있다
  minExtent: 0.1, // 움직인 폭이 이보다(손) 작으면 움직이지 않은 것이다
  sameMax: 0.42, // 움직인 폭에 견준 차이가 이 이하면 같은 모션이다
  sizeMax: 1.5, // 같은 모션이면 움직인 폭이 이 배 안에서만 다르다
  tempoMax: 1.7, // 같은 모션이면 걸린 시간이 이 배 안에서만 다르다
  tempoSlackMs: 80, // 견주기 전에 두 시간에 더한다. 짧은 모션은 화면 두세 개 차이도 비율로는 크다
  takeSameMax: 0.55, // 등록할 때 세 번을 서로 견주는 기준. 쓸 때(sameMax, sizeMax)보다 너그럽다
  takeSizeMax: 1.8,
  otherMin: 0.65, // 다른 기능의 모션과는 차이가 이 이상이어야 등록한다
  returnMs: 1000, // 실행한 뒤 이 안에 시작한 움직임은 손을 되돌리는 것으로 보고 넘긴다
});
export const TAKES = 3; // 한 모션을 등록할 때 하는 횟수
const POSES = 24; // 모션 하나를 같은 시간 간격의 이만큼으로 줄여 비교하고 저장한다
const WARP = 3; // 비교할 때 이만큼의 칸까지 빠르기가 어긋나도 맞춰 본다

const JOINTS = 21;
const PALM = [0, 5, 9, 13, 17]; // 손목과 네 손가락의 뿌리
const dist = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);
const mean = (list) => list.reduce((sum, x) => sum + x, 0) / list.length;
const middle = (list) => [...list].sort((a, b) => a - b)[list.length >> 1];
const ratio = (a, b) => Math.max(a / b, b / a);

// ---- 비교 ----

// 두 자세(또는 두 관절 묶음)의 관절마다의 거리 평균
const gap = (a, b) => mean(a.map((p, j) => dist(p, b[j])));

// 두 화면 사이에 손이 옮긴 거리(손)
export const moved = (from, to) => gap(from.points, to.points) / to.size;

// 움직인 폭: 관절마다 자기 평균 자리에서 떨어진 거리의 평균. 한 방향으로 곧게 가면 간 거리의 1/4쯤이다.
export function extent({ poses }) {
  const center = poses[0].map((_, j) => [0, 1].map((k) => mean(poses.map((pose) => pose[j][k]))));
  return mean(poses.map((pose) => gap(pose, center)));
}

// 두 모션의 차이를 움직인 폭으로 나눈 값. 0이면 똑같다. 처음과 끝은 반드시 서로 맞춘다(DTW).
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
  return row[POSES - 1] / (2 * POSES) / mean([extent(a), extent(b)]);
}

export function sameMotion(a, b, { sameMax, sizeMax } = CONFIG) {
  return ratio(a.ms + CONFIG.tempoSlackMs, b.ms + CONFIG.tempoSlackMs) <= CONFIG.tempoMax
    && ratio(extent(a), extent(b)) <= sizeMax
    && difference(a, b) <= sameMax;
}

// 등록한 세 번 가운데 두 번 이상과 같아야 그 모션이다. 여럿이면 가장 가까운 것을 고른다.
function match(sample, motions) {
  let best = null;
  for (const [id, samples] of Object.entries(motions)) {
    if (samples.filter((s) => sameMotion(sample, s)).length * 2 <= samples.length) continue;
    const d = middle(samples.map((s) => difference(sample, s)));
    if (!best || d < best.d) best = { id, d };
  }
  return best?.id ?? null;
}

// ---- 멈춤과 멈춤 사이의 움직임 찾기 ----

function toFrame(t, points) {
  const size = Math.max(dist(points[0], points[5]), dist(points[0], points[9]), dist(points[0], points[17]), dist(points[5], points[17]));
  return { t, points, size, center: [0, 1].map((k) => mean(PALM.map((j) => points[j][k]))) };
}

// 화면에서의 위치와 손 크기를 없앤 모션. 손가락 모양과 손의 기울기는 남는다.
function toSample(frames) {
  const from = frames[0].t;
  const ms = frames.at(-1).t - from;
  const size = middle(frames.map((f) => f.size));
  let i = 0;
  const poses = Array.from({ length: POSES }, (_, n) => {
    const t = from + (ms * n) / (POSES - 1);
    while (i < frames.length - 2 && frames[i + 1].t < t) i += 1;
    const [a, b] = [frames[i], frames[i + 1]];
    const w = Math.min(1, (t - a.t) / (b.t - a.t));
    return a.points.map((p, j) => [0, 1].map((k) => p[k] + (b.points[j][k] - p[k]) * w));
  });
  const center = [0, 1].map((k) => mean(poses.map((pose) => mean(PALM.map((j) => pose[j][k])))));
  const round = (x) => Math.round(x * 1000) / 1000 + 0; // + 0: 저장하면 사라지는 -0을 0으로 만든다
  return { ms: Math.round(ms), poses: poses.map((pose) => pose.map((p) => p.map((x, k) => round((x - center[k]) / size)))) };
}

// 두 화면 사이에 손이 멈춰 있었다고 볼 만큼 가까운가. 관절마다 따로 떠는 것은 평균하면 줄어들므로 손 전체의 움직임과 따로 본다.
function isNear(a, b) {
  const move = Math.hypot(...[0, 1].map((k) => mean(a.points.map((p, j) => p[k] - b.points[j][k]))));
  return move <= CONFIG.stillMove * a.size && gap(a.points, b.points) <= CONFIG.stillShake * a.size;
}

// 마지막 화면까지 stillMs 동안 멈춰 있었으면 그 구간이 시작하는 자리, 아니면 -1
function stillFrom(frames) {
  const now = frames.at(-1);
  let off = 0;
  for (let i = frames.length - 1; i >= 0; i -= 1) {
    const ok = isNear(now, frames[i]);
    if (now.t - frames[i].t >= CONFIG.stillMs) return ok && off <= CONFIG.stillMiss * (frames.length - i) ? i : -1;
    if (!ok) off += 1;
  }
  return -1;
}

// 돌려주는 함수를 화면마다 부른다. 손마다 따로 본다.
// ended: 방금 끝난 움직임 [{ kind, startedAt, sample, hand, goneAt }]
//   kind: 'motion' | 'short' | 'long'(너무 길게 움직이고 멈춤) | 'lost'(도중에 사라짐) | 'cut'(사라진 사이에 자리를 옮겼거나 움직이며 돌아옴)
//   hand: { from, to } 그 손이 보인 처음과 마지막 시각. 사라졌다 돌아온 손은 새 hand다
//   first, last: 움직이기 시작한 화면과 끝난 화면
//   goneAt: 사라졌다 돌아온 손이면 사라지기 전에 마지막으로 보인 시각, 아니면 null
// state: 'none'(손 없음) | 'moving' | 'still'
// now(): 보이는 손마다 { hand, frame: 마지막 화면, back: 사라졌다 돌아와 아직 멈추지 않았으면 사라지기 전의 hand, 아니면 null,
//   entering: 나타나서(또는 너무 길게 움직이고) 아직 멈춘 적이 없는가 }
// moving(): 아직 끝나지 않은 움직임. ended와 모양이 같다
export function createWatcher() {
  // { frames, hand, start: 마지막으로 멈춰 있던 시각(모르면 null), still,
  //   from: 사라졌다 돌아와 아직 멈추지 않은 손이면 사라진 track, long: 너무 길어졌지만 아직 멈추지 않은 움직임 }
  let tracks = [];
  let gone = []; // 사라진 손

  // 저장한 모션을 다시 읽을 때(isSample)와 같은 길이만 'motion'으로 받는다.
  const kindOf = ({ ms }) => (ms < CONFIG.minSeenMs ? 'short' : ms > CONFIG.maxMs ? 'long' : 'motion');

  // 사라지기 직전의 화면. 그 손이 그 뒤에 다시 보였으면 돌아온 것이 아니라 한두 화면을 잘못 본 것이다.
  const before = ({ from, hand }) => (from && from.hand.to < hand.from ? from.frames.at(-1) : null);

  function finish(track, kind, last) {
    const frames = track.frames.slice(track.frames.findIndex((f) => f.t === track.start), last + 1);
    const origin = before(track);
    if (origin) frames.unshift(origin); // 안 보이는 동안 옮긴 거리도 움직인 것이다
    if (frames.length < 2) return [];
    const sample = toSample(frames);
    if (extent(sample) < CONFIG.minExtent) return [];
    return [{ kind: kind ?? kindOf(sample), startedAt: track.start, sample, hand: track.hand, goneAt: origin?.t ?? null, first: frames[0], last: frames.at(-1) }];
  }

  // 아직 멈추지 않은 움직임
  const open = (track, kind) => track.long ?? (track.start === null ? [] : finish(track, kind, track.frames.length - 1));

  function add(track, frame) {
    const { frames } = track;
    frames.push(frame);
    track.hand.to = frame.t;
    const from = stillFrom(frames);
    track.still = from >= 0;
    if (track.still) {
      const ended = track.long ?? (track.start === null ? [] : finish(track, track.from ? 'cut' : null, from));
      frames.splice(0, from);
      Object.assign(track, { start: frame.t, from: null, long: null });
      return ended;
    }
    if (track.start === null) {
      while (frame.t - frames[1]?.t >= CONFIG.stillMs) frames.shift();
      return [];
    }
    if (frame.t - track.start <= CONFIG.maxMs + CONFIG.stillMs) return [];
    track.long = finish(track, 'long', frames.length - 1);
    track.start = null; // 다시 멈출 때까지는 모션이 시작되지 않는다
    return [];
  }

  return function step(t, hands) {
    const ended = [];
    tracks = tracks.filter((track) => {
      if (t - track.frames.at(-1).t <= CONFIG.lostMs) return true;
      if (!track.still) ended.push(...open(track, track.from ? 'cut' : track.hand.to - track.start > CONFIG.maxMs ? 'long' : 'lost'));
      track.from = null;
      if (!tracks.some((other) => other.from === track)) gone = [...gone, track].slice(-2); // 이미 돌아온 손은 뺀다
      return false;
    });

    // 가까운 것끼리 이어 같은 손으로 본다. 모델이 두 손을 주는 순서는 화면마다 바뀔 수 있다.
    const fresh = new Set(hands.map((points) => toFrame(t, points)).filter((f) => f.size > 0));
    const pairs = tracks.flatMap((track) => [...fresh].map((frame) => ({ track, frame, d: dist(track.frames.at(-1).center, frame.center) / frame.size })))
      .filter((p) => p.d <= CONFIG.jumpMax)
      .sort((a, b) => a.d - b.d);
    const used = new Set();
    for (const { track, frame } of pairs) {
      if (used.has(track) || !fresh.has(frame)) continue;
      used.add(track);
      fresh.delete(frame);
      ended.push(...add(track, frame));
    }
    // 새로 보이는 손은 가장 가까운 자리에서 사라진 손이 돌아온 것으로 본다.
    const missing = new Set([...gone, ...tracks].filter((track) => track.hand.to < t));
    for (const frame of fresh) {
      const far = (track) => dist(track.frames.at(-1).center, frame.center);
      const from = [...missing].sort((a, b) => far(a) - far(b))[0] ?? null;
      missing.delete(from);
      gone = gone.filter((track) => track !== from);
      tracks.push({ frames: [frame], hand: { from: t, to: t }, start: from && t, still: false, from, long: null });
    }

    const state = !tracks.length ? 'none' : tracks.every((track) => track.still) ? 'still' : 'moving';
    const now = () => tracks.map((track) => {
      const back = before(track) && track.from.hand;
      return { hand: track.hand, frame: track.frames.at(-1), back, entering: track.start === null || (track.from !== null && !back) };
    });
    return { ended, state, now, moving: () => tracks.filter((track) => !track.still).flatMap((track) => open(track, 'moving')) };
  };
}

// motions: { 기능 id: 등록한 모션 세 번 }. 돌려주는 함수를 화면마다 부른다.
export function createRecognizer(motions) {
  const watch = createWatcher();
  let quietUntil = -Infinity;
  return function step(t, hands) {
    const { ended, state } = watch(t, hands);
    const hits = ended
      .filter((e) => e.kind === 'motion' && e.startedAt > quietUntil)
      .map((e) => ({ fired: match(e.sample, motions), startedAt: e.startedAt }))
      .filter((h) => h.fired);
    // 두 손이 같은 순간에 서로 다른 모션을 끝내면 어느 쪽인지 알 수 없으므로 실행하지 않는다.
    const hit = new Set(hits.map((h) => h.fired)).size === 1 ? hits[0] : { fired: null, startedAt: null };
    if (hit.fired) quietUntil = t + CONFIG.returnMs;
    return { ...hit, state };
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
