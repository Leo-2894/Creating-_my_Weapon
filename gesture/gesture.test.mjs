// 판단 규칙과 시험 세는 법의 테스트. 실행: node --test gesture/gesture.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createHold } from './rules.mjs';
import { PLAN, createExam, reportText } from './exam.mjs';

const V = { name: 'Victory', score: 0.9 };
const F = { name: 'Closed_Fist', score: 0.9 };
const COMMANDS = ['Victory', 'Closed_Fist'];

// [시작, 끝), 손 모양] 구간을 33ms 간격 프레임으로 넣고 [실행한 시각, 명령]을 모은다.
function run(spans, commands = COMMANDS, step = createHold(commands)) {
  const fires = [];
  for (const [from, to, ...hands] of spans) {
    for (let t = from; t < to; t += 33) {
      const { fired } = step(t, hands);
      if (fired) fires.push([t, fired]);
    }
  }
  return fires;
}
const names = (fires) => fires.map(([, name]) => name);

test('0.7초를 채우기 전에는 실행하지 않고, 채우면 한 번 실행한다', () => {
  assert.deepEqual(run([[0, 690, V], [690, 2000]]), []);
  const fires = run([[0, 1000, V]]);
  assert.deepEqual(names(fires), ['Victory']);
  assert.ok(fires[0][0] >= 700 && fires[0][0] < 740, `실행 시각 ${fires[0][0]}`);
});

test('계속 들고 있으면 다시 실행하지 않는다', () => {
  assert.deepEqual(names(run([[0, 10000, V]])), ['Victory']);
});

test('들고 있는데 몇 프레임을 놓치거나 점수가 낮아져도 푼 것으로 보지 않는다', () => {
  assert.deepEqual(names(run([[0, 1000, V], [1000, 1066], [1066, 3000, V], [3000, 3400], [3400, 6000, V]])), ['Victory']);
  assert.deepEqual(names(run([[0, 1000, V], [1000, 3000, { ...V, score: 0.3 }], [3000, 6000, V]])), ['Victory']);
});

test('0.5초 넘게 풀었다가 다시 하면 다시 실행한다', () => {
  assert.deepEqual(names(run([[0, 1000, V], [1000, 1600], [1600, 2600, V]])), ['Victory', 'Victory']);
});

test('풀지 않고 다른 명령 모양으로 바꾸면 실행하지 않는다', () => {
  assert.deepEqual(names(run([[0, 1000, V], [1000, 5000, F]])), ['Victory']);
});

test('두 손이 서로 다른 명령이면 실행하지 않고, 한 손만 남으면 그때부터 센다', () => {
  assert.deepEqual(run([[0, 5000, V, F]]), []);
  assert.deepEqual(run([[0, 5000, F, V]]), []);
  const fires = run([[0, 600, V], [600, 700, V, F], [700, 2000, V]]);
  assert.deepEqual(names(fires), ['Victory']);
  assert.ok(fires[0][0] >= 1400, `실행 시각 ${fires[0][0]}`);
});

test('다른 손이 명령이 아니거나 두 손이 같은 명령이면 한 번 실행한다', () => {
  assert.deepEqual(names(run([[0, 3000, { name: 'Open_Palm', score: 0.9 }, V]])), ['Victory']);
  assert.deepEqual(names(run([[0, 3000, F, F]])), ['Closed_Fist']);
});

test('점수가 기준보다 낮으면 실행하지 않는다', () => {
  assert.deepEqual(run([[0, 5000, { ...V, score: 0.59 }]]), []);
  assert.deepEqual(names(run([[0, 1000, { ...V, score: 0.6 }]])), ['Victory']);
});

test('유지하다 한 프레임이라도 끊기면 처음부터 센다', () => {
  assert.deepEqual(run([[0, 600, V], [600, 633], [633, 1200, V]]), []);
});

test('화면이 멈춰 보지 못한 시간은 유지한 것으로도, 푼 것으로도 세지 않는다', () => {
  const hold = createHold(COMMANDS);
  assert.equal(hold(0, [V]).fired, null);
  assert.equal(hold(5000, [V]).fired, null);
  assert.deepEqual(names(run([[5033, 6000, V]], COMMANDS, hold)), ['Victory']);
  hold(6000, []);
  hold(9000, []);
  assert.deepEqual(run([[9033, 12000, V]], COMMANDS, hold), []);
});

test('진행 정도와 손을 풀어야 하는지를 알려 준다', () => {
  const hold = createHold(COMMANDS);
  assert.deepEqual(hold(0, []), { fired: null, shape: null, progress: 0, latched: false });
  assert.deepEqual(hold(100, [V]), { fired: null, shape: 'Victory', progress: 0, latched: false });
  hold(300, [V]);
  assert.deepEqual(hold(450, [V]), { fired: null, shape: 'Victory', progress: 0.5, latched: false });
  hold(700, [V]);
  assert.deepEqual(hold(800, [V]), { fired: 'Victory', shape: 'Victory', progress: 1, latched: true });
  assert.deepEqual(hold(833, [V]), { fired: null, shape: null, progress: 0, latched: true });
});

// ---- 시험 세는 법 ----

const PLAN_SMALL = { tries: 2, restMs: 1000, restMaxMs: 3000, windowMs: 2000, talkMs: 10000 };

// 안내를 보고 손짓하는 사람을 흉내 낸다. act(view, 이 안내가 나온 뒤 지난 시간)가 그 프레임의 손 모양을 준다.
function perform(exam, act, { until = () => false, maxMs = 200000 } = {}) {
  const hold = createHold(COMMANDS);
  let key = '';
  let from = 0;
  for (let t = 0; t < maxMs; t += 33) {
    const view = exam.view();
    if (view.phase === 'done' || until(view)) return;
    if (view.phase === 'ready') exam.ready();
    const now = `${view.phase}/${view.section}/${view.index}`;
    if (now !== key) { key = now; from = t; }
    const hands = act(view, t - from);
    exam.step(t, hands, hold(t, hands));
  }
}
const follow = (view, ms) => (view.phase === 'go' && ms >= 200 ? [{ name: view.target, score: 0.9 }] : []);

test('안내대로 하면 구간과 손짓마다 정한 횟수만큼 성공으로 센다', () => {
  const exam = createExam(PLAN_SMALL);
  perform(exam, follow);
  const r = exam.report();
  assert.equal(r.finished, true);
  assert.deepEqual(r.rows.map(({ section, target, tries, ok, wrong, early }) => [section, target, tries, ok, wrong, early]), [
    ['빈손', 'Victory', 2, 2, 0, 0],
    ['빈손', 'Closed_Fist', 2, 2, 0, 0],
    ['상품을 든 손', 'Victory', 2, 2, 0, 0],
    ['상품을 든 손', 'Closed_Fist', 2, 2, 0, 0],
  ]);
  assert.ok(r.medianMs >= 700 && r.medianMs < 740, `가운데 값 ${r.medianMs}`);
  assert.equal(r.talk.ms, 10000);
  assert.deepEqual(r.talk.fires, { Victory: 0, Closed_Fist: 0 });
});

test('시간 안에 못 하면 실패, 다른 명령이 실행되면 따로 센다', () => {
  const exam = createExam(PLAN_SMALL);
  const other = { Victory: 'Closed_Fist', Closed_Fist: 'Victory' };
  perform(exam, (view) => {
    if (view.phase !== 'go' || view.section !== '빈손') return [];
    return view.target === 'Victory' ? [{ name: other[view.target], score: 0.9 }] : [];
  });
  const [v, f] = exam.report().rows;
  assert.deepEqual([v.tries, v.ok, v.wrong, v.medianMs], [2, 0, 2, null]);
  assert.deepEqual([f.tries, f.ok, f.wrong], [2, 0, 0]);
});

test('걸린 시간은 그 손 모양을 처음 알아본 때부터 재고, 중간에 끊겨도 처음부터 잰다', () => {
  const exam = createExam({ ...PLAN_SMALL, tries: 1 });
  perform(exam, (view, ms) => (view.phase === 'go' && (ms < 300 || ms >= 495) ? [{ name: view.target, score: 0.9 }] : []));
  const { medianMs } = exam.report();
  assert.ok(medianMs >= 1190 && medianMs < 1250, `가운데 값 ${medianMs}`);
});

test('안내 전에 실행된 것은 성공으로 세지 않고 따로 센다', () => {
  const exam = createExam({ ...PLAN_SMALL, tries: 1 });
  perform(exam, (view) => (view.phase === 'rest' && view.section === '빈손' && view.target === 'Victory' ? [V] : []));
  const [v] = exam.report().rows;
  assert.deepEqual([v.tries, v.ok, v.early], [1, 0, 1]);
});

test('평소처럼 설명할 때 실제로 실행된 수와, 7가지 모양을 각각 명령으로 썼을 때의 수를 센다', () => {
  const exam = createExam({ ...PLAN_SMALL, tries: 1 });
  perform(exam, (view, ms) => {
    if (view.phase !== 'talk') return [];
    if (ms < 1500) return [F]; // 주먹 한 번
    if (ms >= 3000 && ms < 4500) return [{ name: 'Open_Palm', score: 0.9 }];
    if (ms >= 6000 && ms < 7500) return [V, F]; // 서로 다른 명령이라 실제로는 실행되지 않는다
    return [];
  });
  const { talk } = exam.report();
  assert.deepEqual(talk.fires, { Victory: 0, Closed_Fist: 1 });
  assert.deepEqual(talk.shapes, {
    Closed_Fist: 2, Open_Palm: 1, Pointing_Up: 0, Thumb_Down: 0, Thumb_Up: 0, Victory: 1, ILoveYou: 0,
  });
});

test('화면이 멈춘 동안은 설명한 시간으로 세지 않는다', () => {
  const exam = createExam({ ...PLAN_SMALL, tries: 1 });
  perform(exam, follow, { until: (view) => view.phase === 'talk' });
  const idle = { fired: null, shape: null, progress: 0, latched: false };
  exam.step(1_000_000, [], idle);
  exam.step(9_000_000, [], idle);
  assert.equal(exam.view().phase, 'talk');
  assert.ok(exam.report().talk.ms <= 600, `${exam.report().talk.ms}`);
});

test('중간에 그만두면 끝까지 하지 않았다고 적고, 한 것까지만 보여 준다', () => {
  const exam = createExam(PLAN_SMALL);
  perform(exam, follow, { until: (view) => view.section === '빈손' && view.index === 2 });
  const r = exam.report();
  assert.equal(r.finished, false);
  assert.deepEqual(r.rows.map((x) => x.tries), [1, 1, 0, 0]);
  assert.match(reportText(r), /끝까지 하지 않음/);
});

test('복사할 글에 조건, 횟수, 시간이 들어 있다', () => {
  const exam = createExam(PLAN_SMALL);
  perform(exam, follow);
  const text = reportText(exam.report());
  for (const part of ['0.7초', '0.6', '| 빈손 | 브이 | 2/2 |', '| 상품을 든 손 | 주먹 | 2/2 |', 'ILoveYou']) {
    assert.ok(text.includes(part), `${part} 없음\n${text}`);
  }
});

test('실제 시험은 손짓마다 10번, 설명 5분이다', () => {
  assert.equal(PLAN.tries, 10);
  assert.equal(PLAN.talkMs, 300000);
});

test('페이지는 자기 주소 말고는 어디에도 연결하지 못한다', () => {
  // tasks-vision 라이브러리는 사용 지표를 구글로 보내고 끄는 옵션이 없다. 이 정책이 막는다.
  const html = readFileSync(new URL('./index.html', import.meta.url), 'utf8');
  const policy = html.match(/http-equiv="Content-Security-Policy"\s+content="([^"]+)"/)[1];
  assert.match(policy, /default-src 'self'/);
  assert.match(policy, /connect-src 'self'(;|$)/);
  assert.doesNotMatch(policy, /https?:|\*/);
});
