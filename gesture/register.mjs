// "모션 등록"의 순서와 검사. 카메라와 화면을 모른다: 시각과 보인 손의 관절 좌표만 받는다.
import { CONFIG, TAKES, createRecognizer, createWatcher, difference, extent, labelOf, sameMotion } from './motion.mjs';

export const STEPS = Object.freeze({
  countMs: 3000, // 녹화 전 카운트다운
  takeMs: 6000, // 한 번 녹화할 때 모션을 기다리는 시간
  earlyMs: 500, // "지금"보다 이만큼까지 먼저 시작한 모션도 받는다
  backMs: 1000, // "지금" 전에 이보다 오래 사라졌던 손은 새로 들어온 손으로 본다
  settleMs: 500, // 한 손이 끝난 뒤 다른 손이 끝나기를 기다리는 시간
  checkMs: 30000, // 평소처럼 설명해 보는 검사
});

const seconds = (ms) => `${ms / 1000}초`;
// 함께 보인 적이 없으면 같은 손일 수 있다. 사라졌다 돌아온 손은 새 손처럼 보이기 때문이다.
const maybeSame = (a, b) => a.hand.to < b.hand.from || b.hand.to < a.hand.from || a.hand === b.hand;
const size = (e) => extent(e.sample);
const LOST = '손이 화면에서 사라졌습니다. 모션이 끝나 멈출 때까지 손 전체가 화면 안에 있어야 합니다.';
const REASONS = {
  lost: LOST,
  cut: LOST,
  still: '손이 거의 움직이지 않았습니다. 더 크게 움직이세요.',
  short: `모션이 너무 짧습니다. ${seconds(CONFIG.minMs)}보다 길게 하세요.`,
  long: `모션이 너무 길거나 끝나지 않았습니다. ${seconds(CONFIG.maxMs)} 안에 끝내고, 시작하기 전과 끝난 뒤에 손을 잠깐 멈추세요.`,
  early: '모션을 너무 일찍 시작했습니다. "지금!"이 나온 뒤에 시작하세요.',
  different: '세 번이 서로 너무 다릅니다. 같은 크기와 빠르기로 처음부터 다시 하세요.',
};

// id: 등록할 기능, saved: 이미 등록한 모션들.
export function createRegistration(id, saved, plan = STEPS) {
  const watch = createWatcher();
  const samples = [];
  // count → take → (count → take)×2 → checkReady → check → decide. 잘못되면 rejected에서 next()를 기다린다.
  let phase = 'count';
  let elapsed = 0;
  let last = null;
  let reason = null;
  let from = 0; // 녹화를 시작한 시각
  let settled = null; // 이번 녹화에서 처음 모션이 끝난 시각
  let seen = []; // 이번 녹화에서 끝난 움직임. 손마다 첫 움직임만 담는다
  let recognize = null;
  let wrong = 0;

  const go = (next) => { phase = next; elapsed = 0; };
  const reject = (text) => { reason = text; go('rejected'); };

  function take(sample) {
    samples.push(sample);
    if (samples.length < TAKES) return go('count');
    if (samples.some((a, i) => samples.slice(i + 1).some((b) => !sameMotion(a, b)))) {
      samples.length = 0;
      return reject(REASONS.different);
    }
    const near = Object.keys(saved).find((other) => other !== id
      && saved[other].some((a) => samples.some((b) => difference(a, b) < CONFIG.otherMin)));
    if (near) {
      samples.length = 0;
      return reject(`"${labelOf(near)}"에 등록한 모션과 비슷합니다. 다른 모션으로 처음부터 다시 하세요.`);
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
      return { phase, take: Math.min(samples.length + 1, TAKES), leftMs: Math.max(0, limit - elapsed), reason, wrong };
    },

    samples: () => (phase === 'decide' ? samples : null),

    step(t, hands) {
      // 화면이 멈춰 보지 못한 시간은 세지 않는다.
      elapsed += last === null ? 0 : Math.min(t - last, CONFIG.lostMs);
      last = t;
      const { ended, state, moving } = watch(t, hands);

      if (phase === 'count' && elapsed >= plan.countMs) {
        go('take');
        from = t;
        settled = null;
        seen = [];
      } else if (phase === 'take') {
        // 받을 수 없는 움직임이었어도 그 손의 다음 움직임을 대신 받지 않는다. 다음 것은 손을 되돌리는 움직임이다.
        const isNew = (e) => e.goneAt !== null && e.goneAt < from && e.hand.from - e.goneAt > plan.backMs;
        const isFirst = (e) => !isNew(e) && !seen.some((s) => maybeSame(s, e));
        for (const e of ended.filter(isFirst)) {
          const early = e.startedAt < from - plan.earlyMs;
          seen.push({ ...e, early, kind: early && e.kind !== 'long' ? 'early' : e.kind });
        }
        if (seen.some((e) => ['motion', 'short', 'lost'].includes(e.kind))) settled ??= t;
        // 상품을 든 손도 조금은 움직이므로 가장 크게 움직인 손을 모션을 한 손으로 본다. "지금!" 전부터 움직이던 손은 뒤로 미룬다.
        const main = seen.toSorted((a, b) => a.early - b.early || size(b) - size(a))[0];
        const wait = () => settled === null || (state === 'moving' && t - settled < plan.settleMs)
          || moving().some((e) => isFirst(e) && size(e) > size(main)); // 더 크게 움직이는 손이 멈추기를 기다린다
        if (elapsed < plan.takeMs && wait()) return;
        if (main?.kind === 'motion') return take(main.sample);
        reject(REASONS[main?.kind ?? { none: 'lost', moving: 'long', still: 'still' }[state]]);
      } else if (phase === 'check') {
        if (recognize(t, hands).fired) wrong += 1;
        if (elapsed >= plan.checkMs) go('decide');
      }
    },
  };
}
