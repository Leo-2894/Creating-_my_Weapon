// "모션 등록"의 순서와 검사. 카메라와 화면을 모른다: 시각과 보인 손의 관절 좌표만 받는다.
import { CONFIG, TAKES, createRecognizer, createWatcher, difference, extent, labelOf, moved, sameMotion } from './motion.mjs';

export const STEPS = Object.freeze({
  countMs: 3000, // 녹화 전 카운트다운
  takeMs: 6000, // 한 번 녹화할 때 모션을 기다리는 시간
  earlyMs: 500, // "지금"보다 이만큼까지 먼저 시작한 모션도 받는다
  backMs: 1000, // "지금" 전에 이보다 오래 사라졌던 손은 새로 들어온 손으로 본다
  retryMs: 5000, // 거절한 까닭을 보여 주고 다시 시작하기까지의 시간
  settleMs: 500, // 한 손이 끝난 뒤 다른 손이 끝나기를 기다리는 시간
  checkMs: 30000, // 평소처럼 설명해 보는 검사
});

const seconds = (ms) => `${ms / 1000}초`;
// 함께 보인 적이 없으면 같은 손일 수 있다. 사라졌다 돌아온 손은 새 손처럼 보이기 때문이다.
const maybeSame = (a, b) => a.hand.to < b.hand.from || b.hand.to < a.hand.from || a.hand === b.hand;
const LOOSE = { sameMax: CONFIG.takeSameMax, sizeMax: CONFIG.takeSizeMax };
// 새로 한 것과 서로서로 같은 모션으로 이루어진 가장 큰 묶음(세 번까지)
function alike(takes) {
  const now = takes.at(-1);
  const same = takes.slice(0, -1).filter((a) => sameMotion(a, now, LOOSE));
  const pair = same.flatMap((a, i) => same.slice(i + 1).map((b) => [a, b])).find(([a, b]) => sameMotion(a, b, LOOSE));
  return [...(pair ?? same.slice(-1)), now];
}
const size = (e) => extent(e.sample);
const LOST = '손이 화면에서 사라졌습니다. 모션이 끝나 멈출 때까지 손 전체가 화면 안에 있어야 합니다.';
const REASONS = {
  lost: LOST,
  cut: LOST,
  still: '손이 거의 움직이지 않았습니다. 모션을 했다면 더 크게 하거나 더 빠르게 하세요.',
  slow: '모션이 너무 느리거나 작아서 알아보지 못했습니다. 같은 모션을 더 크게 하거나 더 빠르게 하세요.',
  short: `모션이 너무 짧습니다. ${seconds(CONFIG.minMs)}보다 길게 하세요.`,
  long: `모션이 너무 길거나 끝나지 않았습니다. ${seconds(CONFIG.maxMs)} 안에 끝내고, 시작하기 전과 끝난 뒤에 손을 잠깐 멈추세요.`,
  early: '모션을 너무 일찍 시작했습니다. "지금!"이 나온 뒤에 시작하세요.',
  different: '앞에서 한 것과 서로 너무 다릅니다. 앞에서 한 것은 남아 있으니 같은 크기와 빠르기로 한 번 더 하세요.',
};

// id: 등록할 기능, saved: 이미 등록한 모션들.
export function createRegistration(id, saved, plan = STEPS) {
  const watch = createWatcher();
  let takes = []; // 받은 녹화
  let samples = []; // 그 가운데 서로 같은 것
  // count → take → (count → take)×2 → checkReady → check → decide. 잘못되면 rejected에서 next()를 기다리고, 손이 보이면 조금 뒤 저절로 다시 센다.
  let phase = 'count';
  let elapsed = 0;
  let last = null;
  let reason = null;
  let retry = false; // 저절로 다시 시작해도 되는가
  let from = 0; // 녹화를 시작한 시각
  let settled = null; // 이번 녹화에서 처음 모션이 끝난 시각
  let rest = new Map(); // 손마다 모션을 하기 전의 화면
  let seen = []; // 이번 녹화에서 끝난 움직임. 손마다 첫 움직임만 담는다
  let recognize = null;
  let wrong = 0;

  const go = (next) => { phase = next; elapsed = 0; };
  const reject = (text, again = true) => { reason = text; retry = again; go('rejected'); };

  // 모션을 하기 전의 자세를 기억한다. "지금!"보다 조금 먼저 시작한 모션도 받으므로 그 전의 것이어야 한다.
  function remember(hands) {
    if (phase === 'count' && elapsed <= plan.countMs - plan.earlyMs) rest = new Map();
    for (const { hand, frame, entering } of hands) {
      if (rest.has(hand) && !entering) continue;
      // 사라졌다 돌아온 손은 사라지기 전의 것을 이어받는다. 두 손이 함께 사라졌으면 가까운 것이 그 손의 것이다.
      const [old] = [...rest].filter(([h]) => h.to < hand.from).sort(([, a], [, b]) => moved(a, frame) - moved(b, frame));
      rest.set(hand, old?.[1] ?? frame);
    }
  }
  // 멈춘 줄 알았던 사이에 옮긴 거리
  const hidden = (hand, frame) => moved(rest.get(hand) ?? frame, frame);
  // 그 사이에 모션을 했고, 지금 것은 뒤이은 움직임인가. 옮긴 거리가 짧으면 모션 전의 자세로 되돌아온 것인지 본다.
  function isAfter(e) {
    const d = hidden(e.hand, e.first);
    return d > CONFIG.slowMax || (d > 1.5 * size(e) && hidden(e.hand, e.last) < d / 2);
  }

  function take(sample) {
    takes.push(sample);
    const group = alike(takes);
    if (group.length <= samples.length) return reject(REASONS.different);
    samples = group;
    if (samples.length < TAKES) return go('count');
    const near = Object.keys(saved).find((other) => other !== id
      && saved[other].some((a) => samples.some((b) => difference(a, b) < CONFIG.otherMin)));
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
      const { ended, state, now, moving } = watch(t, hands);
      // "지금!"보다 훨씬 먼저 사라졌던 손이 돌아온 것
      const isNew = (e) => e.goneAt !== null && e.goneAt < from && e.hand.from - e.goneAt > plan.backMs;
      remember(now());
      // 손을 제자리로 옮긴 것이면, 옮긴 뒤의 자세가 모션을 하기 전의 자세다.
      for (const e of ended) if (phase === 'count' || isNew(e)) rest.set(e.hand, e.last);

      if (phase === 'rejected') {
        if (!retry || !hands.length) elapsed = 0; // 손을 다시 들 때까지 기다린다
        if (elapsed >= plan.retryMs) go('count');
      } else if (phase === 'count' && elapsed >= plan.countMs) {
        go('take');
        from = t;
        settled = null;
        seen = [];
      } else if (phase === 'take') {
        // 받을 수 없는 움직임이었어도 그 손의 다음 움직임을 대신 받지 않는다. 다음 것은 손을 되돌리는 움직임이다.
        const isFirst = (e) => !isNew(e) && !seen.some((s) => maybeSame(s, e));
        for (const e of ended.filter(isFirst)) {
          const early = e.startedAt < from - plan.earlyMs;
          const slow = !early && ['motion', 'short'].includes(e.kind) && isAfter(e);
          seen.push({ ...e, early, kind: early && e.kind !== 'long' ? 'early' : slow ? 'slow' : e.kind });
        }
        if (seen.some((e) => ['motion', 'short', 'lost', 'slow'].includes(e.kind))) settled ??= t;
        // 상품을 든 손도 조금은 움직이므로 가장 크게 움직인 손을 모션을 한 손으로 본다. "지금!" 전부터 움직이던 손은 뒤로 미룬다.
        // 다만 그 손이 훨씬 크게 움직였으면 그것이 일찍 시작한 모션이다.
        const [first] = seen.toSorted((a, b) => a.early - b.early || size(b) - size(a));
        const main = seen.find((e) => e.early && size(e) > 2 * size(first)) ?? first;
        const wait = () => settled === null || (state === 'moving' && t - settled < plan.settleMs)
          || moving().some((e) => isFirst(e) && size(e) > size(main)); // 더 크게 움직이는 손이 멈추기를 기다린다
        if (elapsed < plan.takeMs && wait()) return;
        if (main?.kind === 'motion') return take(main.sample);
        const still = now().some((h) => hidden(h.hand, h.frame) > CONFIG.slowMax) ? 'slow' : 'still';
        reject(REASONS[main?.kind ?? { none: 'lost', moving: 'long', still }[state]]);
      } else if (phase === 'check') {
        if (recognize(t, hands).fired) wrong += 1;
        if (elapsed >= plan.checkMs) go('decide');
      }
    },
  };
}
