// "손 기록"의 순서와 남기는 값. 카메라와 화면을 모른다. 파일에 쓰는 일은 받은 file이 한다.
import { createExam } from './exam.mjs';

// 모션 앞뒤로 멈추라고 하지 않으므로, 손이 움직이든 멈추든 정한 시간이 지나면 다음 안내로 간다(restMs와 restMaxMs가 같다).
export const RECORD_PLAN = Object.freeze({ tries: 10, grouped: true, restMs: 2000, restMaxMs: 2000, windowMs: 3500, talkMs: 120000 });
const SAVE_EVERY_MS = 1000; // 이만큼 모일 때마다 저장한다. 창이 갑자기 닫히면 잃는 것도 이쯤이다

const round = (x, digits) => Number(x.toFixed(digits));

// file: { start(): 파일을 만들고 그 자리를 돌려준다, append(글): 뒤에 이어 쓴다 }. 둘 다 Promise이고, 못 쓰면 오류를 낸다.
export function createRecording(file) {
  const steps = createExam(RECORD_PLAN);
  let lines = [];
  let first = null; // 처음, 아직 저장하지 않은 것 가운데 처음, 마지막 화면의 시각
  let from = null;
  let last = null;
  let path = null;
  let savedMs = 0;
  let error = null;
  let closed = false;
  const fail = (e) => { error ??= e; };
  let saving = file.start().then((made) => { path = made; }).catch(fail);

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
    return { ...v, motion: v.target, try: v.target && (v.index % RECORD_PLAN.tries) + 1, error };
  }

  return {
    ready: steps.ready,
    view,

    // t: 규칙이 받는 것과 같은 시각(ms), hands: 규칙이 받는 것과 같은 좌표, findMs: 손을 찾는 데 걸린 시간
    step(t, hands, findMs) {
      if (closed) return;
      steps.step(t, { fired: null, startedAt: null, state: 'still' });
      const { phase, motion, try: nth } = view();
      first ??= t;
      if (!lines.length) from = t;
      last = t;
      // 남기는 것은 이 네 가지뿐이다. 끝까지 한 기록은 마지막 줄의 phase가 'done'이다.
      lines.push(`${JSON.stringify({
        t: round(t, 1),
        hands: hands.map((points) => points.map((p) => p.map((x) => round(x, 5)))),
        findMs: round(findMs, 1),
        guide: { phase, motion, try: nth },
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
