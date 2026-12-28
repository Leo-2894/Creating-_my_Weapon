// "모션 등록"의 순서와 검사. 카메라와 화면을 모른다: 시각과 보인 손의 관절 좌표만 받는다.
import { CONFIG, TAKES, createRecognizer, createWatcher, difference, extent, labelOf, sameMotion } from './motion.mjs';

export const STEPS = Object.freeze({
  countMs: 3000, // 녹화 전 카운트다운
  takeMs: 6000, // 한 번 녹화할 때 모션을 기다리는 시간
  earlyMs: 500, // "지금"보다 이만큼까지 먼저 시작한 모션도 받는다
  settleMs: 500, // 한 손이 끝난 뒤 다른 손이 끝나기를 기다리는 시간
  checkMs: 30000, // 평소처럼 설명해 보는 검사
});

const seconds = (ms) => `${ms / 1000}초`;
const REASONS = {
  lost: '손이 화면에서 사라졌습니다. 모션이 끝나 멈출 때까지 손 전체가 화면 안에 있어야 합니다.',
  still: '손이 거의 움직이지 않았습니다. 더 크게 움직이세요.',
  short: `모션이 너무 짧습니다. ${seconds(CONFIG.minMs)}보다 길게 하세요.`,
  long: `모션이 끝나지 않았습니다. ${seconds(CONFIG.maxMs)} 안에 끝내고, 시작하기 전과 끝난 뒤에 손을 잠깐 멈추세요.`,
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
  let settled = null; // 이번 녹화에서 처음 움직임이 끝난 시각
  let seen = []; // 이번 녹화에서 끝난 움직임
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
      const { ended, state } = watch(t, hands);

      if (phase === 'count' && elapsed >= plan.countMs) {
        go('take');
        from = t;
        settled = null;
        seen = [];
      } else if (phase === 'take') {
        seen.push(...ended.filter((e) => e.startedAt >= from - plan.earlyMs));
        // 쉬지 않고 흔들리는 다른 손('long') 때문에 끝내지는 않는다.
        if (seen.some((e) => e.kind !== 'long')) settled ??= t;
        const over = elapsed >= plan.takeMs;
        if (!over && (settled === null || (state === 'moving' && t - settled < plan.settleMs))) return;
        // 상품을 든 손도 조금은 움직이므로 가장 크게 움직인 것을 고른다.
        const biggest = (list) => list.sort((a, b) => extent(b.sample) - extent(a.sample))[0];
        const good = biggest(seen.filter((e) => e.kind === 'motion'));
        if (good) return take(good.sample);
        const bad = biggest(seen)?.kind;
        reject(REASONS[bad ?? { none: 'lost', moving: 'long', still: 'still' }[state]]);
      } else if (phase === 'check') {
        if (recognize(t, hands).fired) wrong += 1;
        if (elapsed >= plan.checkMs) go('decide');
      }
    },
  };
}
