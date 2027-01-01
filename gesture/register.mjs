// "모션 등록"의 순서와 검사. 카메라와 화면을 모른다: 시각과 보인 손의 관절 좌표만 받는다.
import { CONFIG, TAKES, createRecognizer, createTracker, difference, labelOf, movesIn, otherHand, piecesOf, sameMotion } from './motion.mjs';

export const STEPS = Object.freeze({
  countMs: 3000, // 녹화 전 카운트다운
  takeMs: 4000, // 한 번 녹화하는 시간. 앞뒤로 멈추지 않아도 되므로 끝까지 본다
  earlyMs: 500, // "지금"보다 이만큼까지 먼저 시작한 모션도 받는다
  retryMs: 5000, // 거절한 까닭을 보여 주고 다시 시작하기까지의 시간
  checkMs: 30000, // 평소처럼 설명해 보는 검사
});

const LOOSE = { sameMax: CONFIG.takeSameMax, sizeMax: CONFIG.takeSizeMax };
const REASONS = {
  none: '손이 화면에 보이지 않았습니다. 손 전체가 화면 안에 들어오게 하고 다시 하세요.',
  still: '손이 거의 움직이지 않았습니다. "지금!"이 나오면 모션을 더 크게 하세요.',
  short: `모션이 너무 짧습니다. ${CONFIG.minMs / 1000}초보다 길게 하세요.`,
  both: '두 손이 함께 크게 움직였습니다. 모션은 한 손으로 하고, 다른 손은 되도록 움직이지 말고 다시 하세요.',
  different: '앞에서 한 것과 서로 너무 다릅니다. 앞에서 한 것은 남아 있으니 같은 크기와 빠르기로 한 번 더 하세요.',
};

// 손이 화면에 들어오는(또는 녹화 전부터 하던) 움직임은 뒤에 다른 움직임이 있으면 뺀다.
function settled(frames) {
  const moves = movesIn(frames);
  return moves.length > 1 && moves[0].from === frames[0].t ? moves.slice(1) : moves;
}

// 녹화 한 번에서 모션일 수 있는 부분들. 가장 많이 움직인 것의 절반도 안 움직인 것(상품을 든 손, 자세를 고친 것)은 뺀다. 없으면 까닭을 돌려준다.
// from: 볼 구간의 처음, now: 이때부터 손이 한 번도 안 보였으면 손이 없던 것이다
function read(tracks, from, now) {
  const moves = tracks.map((track) => ({ track, frames: track.filter((f) => f.t >= from) })).filter(({ frames }) => frames.length > 1)
    .flatMap(({ track, frames }) => settled(frames).map((move, nth) => ({ track, frames, move, nth })));
  const least = Math.max(...moves.map((m) => m.move.way)) / 2;
  const pieces = moves.flatMap(({ track, frames, move, nth }) => piecesOf(frames, move)
    .map((piece) => ({ ...piece, nth, other: otherHand(tracks, track, piece.from, piece.from + piece.sample.ms) }))).filter((p) => p.way >= least);
  // 다른 손이 함께 움직인 것은 쓸 때 알아보지 않으므로 등록하지 않는다.
  const alone = pieces.filter((p) => p.other <= CONFIG.otherMax);
  if (alone.length) return { pieces: alone };
  if (pieces.length) return { why: REASONS.both };
  if (!tracks.some((frames) => frames.at(-1).t >= now)) return { why: REASONS.none };
  return { why: moves.some(({ move }) => move.to - move.from < CONFIG.minMs && move.way > 2 * CONFIG.minExtent) ? REASONS.short : REASONS.still };
}

// 마지막 녹화와 앞의 녹화들에 함께 들어 있는 움직임. 세 번에 든 것이 있으면 셋, 없으면 둘, 그것도 없으면 하나다.
function shared(takes) {
  const now = takes.at(-1);
  const before = takes.slice(0, -1);
  for (const piece of now) piece.same = new Set(before.flat().filter((p) => sameMotion(piece.sample, p.sample, LOOSE)));
  const pairs = now.flatMap((p) => [...p.same].map((q) => [q, p]));
  const triples = pairs.flatMap(([q, p]) => [...p.same].filter((r) => q.same?.has(r)).map((r) => [r, q, p]));
  const groups = triples.length ? triples : pairs;
  if (!groups.length) return [now[0].sample];
  // 많이 움직이고 서로 가까운 것이 좋다. 비슷하게 좋으면 먼저 한 움직임을 고른다. 뒤의 것은 손을 되돌리는 움직임이기 쉽다.
  const scored = groups.map((group) => {
    const far = Math.max(...group.flatMap((a, i) => group.slice(i + 1).map((b) => difference(a.sample, b.sample))));
    return { group, nth: group.reduce((sum, p) => sum + p.nth, 0), good: Math.min(...group.map((p) => p.way)) * (1 - far) };
  });
  const best = Math.max(...scored.map((g) => g.good));
  return scored.filter((g) => g.good >= best / 2).sort((a, b) => a.nth - b.nth || b.good - a.good)[0].group.map((p) => p.sample);
}

// whole을 하는 동안 part로 알아보는가
function contains(whole, part) {
  const step = createRecognizer({ part });
  return whole.poses.some((pose, i) => step((whole.ms * i) / (whole.poses.length - 1), [pose]).fired);
}
const isNear = (a, b) => a.some((x) => b.some((y) => difference(x, y) < CONFIG.otherMin))
  || [[a, b], [b, a]].some(([wholes, part]) => wholes.filter((whole) => contains(whole, part)).length * 2 > wholes.length);

// id: 등록할 기능, saved: 이미 등록한 모션들.
export function createRegistration(id, saved, plan = STEPS) {
  const track = createTracker();
  let takes = []; // 받은 녹화마다 모션일 수 있는 부분들
  let samples = []; // 녹화들에 함께 들어 있는 움직임
  // count → take → (count → take)×2 → checkReady → check → decide. 잘못되면 rejected에서 next()를 기다리고, 손이 보이면 조금 뒤 저절로 다시 센다.
  let phase = 'count';
  let elapsed = 0;
  let last = null;
  let reason = null;
  let retry = false; // 저절로 다시 시작해도 되는가
  let from = 0; // 녹화를 시작한 시각
  let seen = new Set(); // 이번 녹화에서 보인 손
  let recognize = null;
  let wrong = 0;

  const go = (next) => { phase = next; elapsed = 0; };
  const reject = (text, again = true) => { reason = text; retry = again; go('rejected'); };

  function finishTake() {
    const { pieces, why } = read([...seen], from - plan.earlyMs, from + plan.earlyMs);
    if (why) return reject(why);
    takes.push(pieces);
    const group = shared(takes);
    if (group.length <= samples.length) return reject(REASONS.different);
    samples = group;
    if (samples.length < TAKES) return go('count');
    const near = Object.keys(saved).find((other) => other !== id && isNear(saved[other], samples));
    if (near) {
      takes = [];
      samples = [];
      return reject(`"${labelOf(near)}"에 등록한 모션과 비슷합니다. 다른 모션으로 처음부터 다시 하세요.`, false);
    }
    go('checkReady');
  }

  return {
    next() {
      if (phase === 'rejected') go('count');
      if (phase === 'checkReady') { recognize = createRecognizer({ [id]: samples }); go('check'); }
    },

    view() {
      const limit = { count: plan.countMs, take: plan.takeMs, check: plan.checkMs }[phase] ?? 0;
      return { phase, take: Math.min(samples.length + 1, TAKES), leftMs: Math.max(0, limit - elapsed), reason, retry, wrong };
    },

    samples: () => (phase === 'decide' ? samples : null),

    step(t, hands) {
      // 화면이 멈춰 보지 못한 시간은 세지 않는다.
      elapsed += last === null ? 0 : Math.min(t - last, CONFIG.lostMs);
      last = t;
      const tracks = track(t, hands);

      if (phase === 'rejected') {
        if (!retry || !hands.length) elapsed = 0; // 손을 다시 들 때까지 기다린다
        if (elapsed >= plan.retryMs) go('count');
      } else if (phase === 'count' && elapsed >= plan.countMs) {
        go('take');
        from = t;
        seen = new Set(tracks);
      } else if (phase === 'take') {
        for (const frames of tracks) seen.add(frames);
        if (elapsed >= plan.takeMs) finishTake();
      } else if (phase === 'check') {
        if (recognize(t, hands).fired) wrong += 1;
        if (elapsed >= plan.checkMs) go('decide');
      }
    },
  };
}
