// "손 기록"의 순서와 남기는 값. 카메라와 화면을 모른다. 파일에 쓰는 일은 받은 file이 한다.
import { PLAN, createExam } from './exam.mjs';
import { createRecognizer, pack, unpack } from './motion.mjs';

// 모션 앞뒤로 멈추라고 하지 않으므로, 손이 움직이든 멈추든 정한 시간이 지나면 다음 안내로 간다(restMs와 restMaxMs가 같다).
export const RECORD_PLAN = Object.freeze({ ...PLAN, grouped: true, restMs: 2000, restMaxMs: 2000, windowMs: 3500, talkMs: 300000 });
// "다음 상품"의 새 모션 후보를 견줄 때의 순서(LC-140). 등록된 모션은 그대로 두고, 설명은 하지 않는다.
export const CANDIDATE_PLAN = Object.freeze({ ...RECORD_PLAN, targets: ['후보 1', '후보 2', '후보 3'], talkMs: 0 });
const SAVE_EVERY_MS = 1000; // 이만큼 모일 때마다 저장한다. 창이 갑자기 닫히면 잃는 것도 이쯤이다

const round = (x, digits) => Number(x.toFixed(digits));

// 기록 파일의 글을 읽는다. 첫 줄은 기록할 때 등록되어 있던 모션이다. 2026년의 기록에는 그 줄이 없어 motions가 null이다.
export function readRecording(text) {
  const lines = text.trimEnd().split('\n');
  const motions = lines[0].startsWith('{"version"') ? unpack(lines.shift()) : null;
  return { motions, rows: lines.map((line) => JSON.parse(line)) };
}

// file: { start(글): 그 글로 시작하는 파일을 만들고 그 자리를 돌려준다, append(글): 뒤에 이어 쓴다 }. 둘 다 Promise이고, 못 쓰면 오류를 낸다.
// motions: 지금 등록된 모션. 나중에 같은 상황을 다시 볼 수 있게 함께 저장한다.
export function createRecording(file, motions, plan = RECORD_PLAN) {
  const steps = createExam(plan);
  const recognize = createRecognizer(motions);
  let lines = [];
  let first = null; // 처음, 아직 저장하지 않은 것 가운데 처음, 마지막 화면의 시각
  let from = null;
  let last = null;
  let path = null;
  let savedMs = 0;
  let error = null;
  let closed = false;
  const fail = (e) => { error ??= e; };
  let saving = file.start(`${pack(motions)}\n`).then((made) => { path = made; }).catch(fail);

  // 앞의 것을 다 쓴 다음에 쓴다. 한 번 실패하면 그 뒤는 쓰지 않아, 파일에는 빈틈없는 앞부분만 남는다.
  function save() {
    if (!lines.length) return;
    const text = lines.join('');
    const ms = last - first;
    lines = [];
    saving = saving.then(async () => {
      if (error) return;
      await file.append(text);
      savedMs = ms;
    }).catch(fail);
  }

  function view() {
    const v = steps.view();
    return { ...v, plan, motion: v.target, try: v.target && (v.index % plan.tries) + 1, error };
  }

  return {
    ready: steps.ready,
    view,

    // at: 규칙이 받는 것과 같은 시각(ms), seen: 규칙이 받는 것과 같은 좌표, findMs: 손을 찾는 데 걸린 시간
    step(at, seen, findMs) {
      if (closed) return;
      // 저장하는 값을 그대로 규칙에 넣는다. 그래야 파일을 다시 넣었을 때 같은 순간에 같은 기능을 알아본다.
      const t = round(at, 1);
      const hands = seen.map((points) => points.map((p) => p.map((x) => round(x, 5))));
      const { fired } = recognize(t, hands);
      // 알아봐도 안내는 정한 시간대로 간다.
      steps.step(t, { fired: null, startedAt: null, state: 'still' });
      const { phase, motion, try: nth } = view();
      first ??= t;
      if (!lines.length) from = t;
      last = t;
      // 남기는 것은 이 다섯 가지뿐이다. 끝까지 한 기록은 마지막 줄의 phase가 'done'이다.
      lines.push(`${JSON.stringify({
        t,
        hands,
        findMs: round(findMs, 1),
        guide: { phase, motion, try: nth },
        fired,
      })}\n`);
      if (t - from >= SAVE_EVERY_MS) save();
    },

    // 남은 것을 마저 쓰고 결과를 돌려준다.
    async close() {
      closed = true;
      save();
      await saving;
      return { path, savedMs, finished: steps.view().phase === 'done' && !error, error };
    },
  };
}
