// 모션을 알아보는 규칙, 등록, 저장, 시험 세는 법, 지나온 길, 손 기록의 테스트. 실행: node --test gesture/gesture.test.mjs
// 손 좌표는 모두 지어낸 것이다. 통과해도 실제 손을 잘 알아본다는 증거는 아니다.
import test from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, mkdtempSync, readFileSync, readdirSync, rmSync } from 'node:fs';
import { request } from 'node:http';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { ACTIONS, CONFIG, TAKES, createRecognizer, createWatcher, pack, sameMotion, unpack } from './motion.mjs';
import { STEPS, createRegistration } from './register.mjs';
import { PLAN, createExam, reportText } from './exam.mjs';
import { TRAIL_MS, createTrails } from './overlay.mjs';
import { RECORD_PLAN, createRecording } from './record.mjs';
import { createPage } from './serve.mjs';

// ---- 지어낸 손 ----

const FRAME = 40; // 화면 사이의 시간(ms)
// 손바닥 크기가 1인 편 손과 주먹의 관절 21개
const OPEN = [[0, 0], [-0.35, -0.2], [-0.6, -0.45], [-0.8, -0.7], [-0.95, -0.9], [-0.3, -0.95], [-0.35, -1.4], [-0.37, -1.7],
  [-0.38, -1.95], [0, -1], [0, -1.5], [0, -1.85], [0, -2.1], [0.25, -0.93], [0.28, -1.4], [0.3, -1.7], [0.31, -1.95],
  [0.48, -0.8], [0.55, -1.15], [0.6, -1.4], [0.63, -1.6]];
const FIST = OPEN.map(([x, y], j) => (j > 4 && j % 4 !== 1 ? [x * 0.8, -0.6] : [x, y]));

const ease = (u) => (1 - Math.cos(Math.PI * u)) / 2;
// 0~1의 진행 정도에 따른 손의 자리(손바닥 크기 단위). 모두 (0, 0)에서 시작한다.
const PATH = {
  right: (u) => [3 * ease(u), 0],
  left: (u) => [-3 * ease(u), 0],
  up: (u) => [0, -2.5 * ease(u)],
  down: (u) => [0, 2.5 * ease(u)],
  circle: (u) => [1.2 * Math.sin(2 * Math.PI * ease(u)), 1.2 * Math.cos(2 * Math.PI * ease(u)) - 1.2],
  half: (u) => [1.5 * ease(u), 0],
  rightThenDown: (u) => (u < 0.5 ? [3 * ease(2 * u), 0] : [3, 2.5 * ease(2 * u - 1)]),
  rightAndBack: (u) => [1.5 * (1 - Math.cos(2 * Math.PI * u)), 0],
  rightRising: (u) => [3 * ease(u), -3 * ease(u) ** 2],
  stay: () => [0, 0],
};

const hand = ([x, y], { size = 0.15, at = [0.6, 0.6], shape = OPEN } = {}) => shape.map(([a, b]) => [at[0] + size * (x + a), at[1] + size * (y + b)]);

// 구간을 이어 화면마다의 손 자리를 만든다. [경로 이름, 걸리는 시간]은 앞 구간이 끝난 자리에서 이어 움직이고, null은 손이 안 보이는 것이다.
function script(...spans) {
  const out = [];
  let at = [0, 0];
  for (const [name, ms] of spans) {
    const n = Math.round(ms / FRAME);
    for (let i = 1; i <= n; i += 1) {
      const p = name === null ? null : PATH[name](i / n);
      out.push(p && [at[0] + p[0], at[1] + p[1]]);
    }
    if (name !== null) at = at.map((v, k) => v + PATH[name](1)[k]);
  }
  return out;
}
const motion = (name, ms = 1000) => script(['stay', 600], [name, ms], ['stay', 600]);

// 화면마다의 손들을 규칙에 넣고 실행된 기능을 모은다.
function feed(step, scenes, from = 0) {
  const fired = [];
  scenes.forEach((hands, i) => {
    const r = step(from + i * FRAME, hands);
    if (r.fired) fired.push(r.fired);
  });
  return fired;
}
const alone = (positions, look) => positions.map((p) => (p ? [hand(p, look)] : []));

// 규칙이 실제로 만들어 내는 모션으로 등록한 세 번을 준비한다. 세 번은 빠르기와 크기가 조금씩 다르다.
function samplesOf(name) {
  return [[1000, 0.15], [1080, 0.16], [920, 0.14]].map(([ms, size]) => {
    const watch = createWatcher();
    const ended = alone(motion(name, ms), { size }).flatMap((hands, i) => watch(i * FRAME, hands).ended);
    assert.deepEqual(ended.map((e) => e.kind), ['motion']);
    return ended[0].sample;
  });
}
const quick = (name) => { // 0.25초 모션으로 등록한 세 번
  const { reg } = register('next', {}, takesOf(name, [[240, 0.15], [280, 0.16], [240, 0.14]]));
  return reg.samples();
};
const MOTIONS = { next: samplesOf('right'), chat: samplesOf('circle'), end: samplesOf('up') };
const run = (positions, look) => feed(createRecognizer(MOTIONS), alone(positions, look));

// ---- 알아보기 (M-2) ----

test('등록한 모션을 하면 연결된 기능이 한 번 실행된다', () => {
  assert.deepEqual(run(motion('right')), ['next']);
  assert.deepEqual(run(motion('circle')), ['chat']);
  assert.deepEqual(run(motion('up')), ['end']);
  assert.deepEqual(run(script(['stay', 600], ['right', 1000], ['stay', 10000])), ['next']);
});

test('화면에서의 위치, 카메라와의 거리, 빠르기가 조금 달라도 알아본다', () => {
  for (const at of [[0.2, 0.4], [0.9, 0.9]]) assert.deepEqual(run(motion('right'), { at }), ['next'], `위치 ${at}`);
  for (const size of [0.08, 0.1, 0.2, 0.3]) assert.deepEqual(run(motion('right'), { size }), ['next'], `크기 ${size}`);
  for (const ms of [720, 1500]) assert.deepEqual(run(motion('right', ms)), ['next'], `길이 ${ms}`);
});

test('카메라의 화면 수가 적거나 관절이 조금 떨려도 알아본다', () => {
  let seed = 1;
  const shake = () => { seed = (seed * 16807) % 2147483647; return (seed / 2147483647 - 0.5) * 0.008; }; // 손바닥 크기의 약 ±3%
  const scenes = alone(motion('right')).map((hands) => hands.map((points) => points.map(([x, y]) => [x + shake(), y + shake()])));
  assert.deepEqual(feed(createRecognizer(MOTIONS), scenes), ['next']);
  const slow = createRecognizer(MOTIONS);
  const fired = alone(motion('right')).flatMap((hands, i) => (i % 3 ? [] : [slow(i * FRAME, hands).fired])).filter(Boolean);
  assert.deepEqual(fired, ['next']);
});

test('멈춘 손과 조금 흔들리는 손은 실행하지 않는다', () => {
  assert.deepEqual(run(script(['stay', 20000])), []);
  assert.deepEqual(run(Array.from({ length: 500 }, (_, i) => [0.05 * Math.sin(i), 0.05 * Math.cos(i * 1.3)])), []);
});

test('등록하지 않은 다른 모션은 실행하지 않는다', () => {
  for (const name of ['left', 'down', 'rightAndBack']) assert.deepEqual(run(motion(name)), [], name);
});

test('등록한 모션과 똑같이 시작하지만 다르게 끝나는 움직임은 실행하지 않는다', () => {
  // 앞부분은 등록한 "오른쪽으로"와 같다. 멈출 때까지의 움직임 전체를 견주므로 앞부분만 같아서는 실행되지 않는다.
  assert.deepEqual(run(script(['stay', 600], ['right', 1000], ['down', 1000], ['stay', 600])), [], '이어서 아래로');
  assert.deepEqual(run(script(['stay', 600], ['right', 1000], ['left', 1000], ['stay', 600])), [], '이어서 되돌아옴');
  assert.deepEqual(run(script(['stay', 600], ['right', 1000], ['circle', 1000], ['stay', 600])), [], '이어서 동그라미');
  // 전체 길이가 등록한 것과 같아도 마찬가지다.
  for (const name of ['rightThenDown', 'rightAndBack', 'rightRising', 'half']) assert.deepEqual(run(motion(name)), [], name);
});

test('등록한 모션이 끝났어도 멈추기 전에는 실행하지 않는다', () => {
  const step = createRecognizer(MOTIONS);
  const scenes = alone(script(['stay', 600], ['right', 1000], ['stay', 600]));
  const at = scenes.findIndex((hands, i) => step(i * FRAME, hands).fired) * FRAME;
  assert.ok(at > 600 + 1000 && at <= 600 + 1000 + 400, `실행 시각 ${at}`);
});

test('쉬지 않고 움직이는 손은 그 안에 등록한 모션이 들어 있어도 실행하지 않는다', () => {
  // 멈춤이 없으므로 모션의 시작과 끝이 정해지지 않는다.
  const busy = Array.from({ length: 20 }, () => [['right', 1000], ['circle', 1000], ['left', 1000], ['up', 1000], ['down', 1000]]).flat();
  assert.deepEqual(run(script(...busy)), []);
  assert.deepEqual(run(script(['stay', 600], ...busy, ['stay', 600])), []);
});

test('설명하는 손처럼 여기저기 5분 동안 쉬지 않고 움직여도 실행하지 않는다', () => {
  // 서로 어긋난 느린 흔들림을 더한 것. 어느 순간에도 0.3초 동안 멈추지 않는다.
  const talk = Array.from({ length: 300000 / FRAME }, (_, i) => {
    const s = (i * FRAME) / 1000;
    return [1.2 * Math.sin(2.1 * s) + 0.8 * Math.sin(3.7 * s + 1), 0.9 * Math.cos(2.9 * s) + 0.7 * Math.sin(4.3 * s + 2)];
  });
  assert.deepEqual(run(talk), []);
});

test('도중에 손이 사라져 끊긴 모션은 실행하지 않는다', () => {
  const whole = motion('right');
  const hide = (from, ms) => whole.map((p, i) => (i * FRAME >= from && i * FRAME < from + ms ? null : p));
  assert.deepEqual(run(hide(1000, 400)), []);
  assert.deepEqual(run(hide(1000, 10000)), []);
  assert.deepEqual(run(hide(0, 1000)), [], '이미 움직이면서 나타난 손');
  assert.deepEqual(run(hide(1000, 120)), ['next'], '두세 화면을 놓친 것은 끊긴 것이 아니다');
});

test('화면이 멈춰 보지 못한 동안의 움직임은 실행하지 않는다', () => {
  const step = createRecognizer(MOTIONS);
  const scenes = alone(motion('right'));
  const fired = scenes.map((hands, i) => step(i * FRAME + (i > 25 ? 3000 : 0), hands).fired).filter(Boolean);
  assert.deepEqual(fired, []);
});

test('너무 짧거나 너무 긴 움직임, 등록한 것보다 훨씬 느린 움직임은 실행하지 않는다', () => {
  assert.deepEqual(run(motion('right', 2300)), []);
  assert.deepEqual(run(motion('right', 320)), []);
  assert.deepEqual(feed(createRecognizer({ next: quick('right') }), alone(motion('right', 1000))), []);
  assert.deepEqual(run(motion('right', 4200)), []);
});

test('상품을 든 다른 손이 멈춰 있든 움직이든, 모델이 손의 순서를 바꾸든 알아본다', () => {
  const other = { at: [2, 0.7], shape: FIST };
  const moving = motion('right');
  const scenes = (held) => moving.map((p, i) => {
    const two = [hand(p, { at: [0.3, 0.6] }), hand(held(i), other)];
    return i % 2 ? two : two.reverse();
  });
  assert.deepEqual(feed(createRecognizer(MOTIONS), scenes(() => [0, 0])), ['next']);
  assert.deepEqual(feed(createRecognizer(MOTIONS), scenes((i) => [0.5 * Math.sin(i / 3), 0.4 * Math.cos(i / 4)])), ['next']);
});

test('두 손이 같은 모션을 함께 하면 한 번만, 서로 다른 모션을 함께 하면 실행하지 않는다', () => {
  const both = (a, b) => motion(a).map((p, i) => [hand(p, { at: [0.3, 0.6] }), hand(motion(b)[i], { at: [2, 0.6] })]);
  assert.deepEqual(feed(createRecognizer(MOTIONS), both('right', 'right')), ['next']);
  assert.deepEqual(feed(createRecognizer(MOTIONS), both('right', 'up')), []);
});

test('실행한 뒤 손을 바로 되돌리는 움직임은 넘기고, 다시 하면 다시 실행한다', () => {
  const motions = { next: samplesOf('right'), chat: samplesOf('left') };
  const go = (...spans) => feed(createRecognizer(motions), alone(script(...spans)));
  assert.deepEqual(go(['stay', 600], ['right', 1000], ['stay', 600], ['left', 1000], ['stay', 600]), ['next']);
  assert.deepEqual(go(['stay', 600], ['right', 1000], ['stay', 600], ['left', 1000], ['stay', 600], ['right', 1000], ['stay', 600]), ['next', 'next']);
  assert.deepEqual(go(['stay', 600], ['right', 1000], ['stay', 2000], ['left', 1000], ['stay', 600]), ['next', 'chat']);
});

test('등록한 것이 없으면 아무것도 실행하지 않고, 등록한 것만 실행한다', () => {
  assert.deepEqual(feed(createRecognizer({}), alone(motion('right'))), []);
  assert.deepEqual(feed(createRecognizer({ chat: MOTIONS.chat }), alone(motion('right'))), []);
});

// ---- 등록 (M-1) ----

// 등록 안내를 따라 하는 사람을 흉내 낸다. takes: 녹화마다 할 움직임(부족하면 마지막 것을 되풀이한다)
function register(id, saved, takes, { check = [], stopAt = [] } = {}) {
  const reg = createRegistration(id, saved);
  const seen = [];
  let n = -1;
  let from = 0;
  let key = '';
  for (let t = 0; t < 120000; t += FRAME) {
    const view = reg.view();
    if (view.phase !== key) {
      key = view.phase;
      from = t;
      seen.push(key);
      if (key === 'take') n += 1;
      if (key === 'rejected' || key === 'decide' || stopAt.includes(key)) return { reg, view, seen };
      if (key === 'checkReady') reg.next();
    }
    const list = { take: takes[Math.min(n, takes.length - 1)], check: alone(check) }[view.phase] ?? [];
    const i = (t - from) / FRAME;
    reg.step(t, list[i] ?? (view.phase === 'take' ? list.at(-1) : null) ?? [hand([0, 0])]);
  }
  throw new Error(`끝나지 않음: ${key}`);
}
const takesOf = (name, spec = [[1000, 0.15], [1100, 0.17], [900, 0.14]]) => spec.map(([ms, size]) => alone(motion(name, ms), { size }));

test('카운트다운 뒤 같은 모션을 세 번 하고 30초 검사를 거치면 저장할 모션이 나온다', () => {
  const { reg, view, seen } = register('next', {}, takesOf('right'));
  assert.deepEqual(seen, ['count', 'take', 'count', 'take', 'count', 'take', 'checkReady', 'check', 'decide']);
  assert.equal(view.wrong, 0);
  assert.equal(reg.samples().length, 3);
  assert.deepEqual(feed(createRecognizer({ next: reg.samples() }), alone(motion('right'))), ['next']);
  assert.equal(STEPS.checkMs, 30000);
});

test('30초 검사에서 그 모션으로 잘못 알아본 수를 센다', () => {
  const check = script(['stay', 600], ['right', 1000], ['stay', 1500], ['left', 1000], ['stay', 1500], ['right', 1000], ['stay', 600]);
  assert.equal(register('next', {}, takesOf('right'), { check }).view.wrong, 2);
});

test('검사를 마치기 전에는 저장할 모션을 주지 않는다', () => {
  for (const phase of ['take', 'checkReady', 'check']) {
    assert.equal(register('next', {}, takesOf('right'), { stopAt: [phase] }).reg.samples(), null, phase);
  }
});

test('잘못된 등록은 이유를 알려 주고 거절한다', () => {
  const gone = script(['stay', 600], ['right', 1000]).slice(0, 27);
  const cases = [
    ['손이 사라짐', [[...alone(gone), ...Array(200).fill([])]], /사라졌습니다/],
    ['손이 처음부터 없음', [Array(200).fill([])], /사라졌습니다/],
    ['움직이지 않음', [alone(script(['stay', 8000]))], /거의 움직이지 않았습니다/],
    ['너무 짧음', [alone(motion('right', 80))], /너무 짧습니다/],
    ['너무 김', [alone(motion('right', 4300))], /끝나지 않았습니다/],
    ['멈추지 않음', [alone(script(...Array(10).fill([['right', 900], ['left', 900]]).flat()))], /끝나지 않았습니다/],
    ['세 번이 서로 다름', [...takesOf('right').slice(0, 2), alone(motion('up'))], /서로 너무 다릅니다/],
    ['세 번의 크기가 다름', [...takesOf('right').slice(0, 2), alone(motion('half'))], /서로 너무 다릅니다/],
  ];
  for (const [name, takes, reason] of cases) {
    const { reg, view } = register('next', {}, takes);
    assert.equal(view.phase, 'rejected', name);
    assert.match(view.reason, reason, name);
    assert.equal(reg.samples(), null, name);
  }
});

test('다른 기능에 등록한 모션과 비슷하면 거절하고, 같은 기능을 다시 등록하는 것은 된다', () => {
  const { view } = register('chat', { next: MOTIONS.next }, takesOf('right'));
  assert.equal(view.phase, 'rejected');
  assert.match(view.reason, /"다음 상품"에 등록한 모션과 비슷합니다/);
  // 빠르기만 다른 것도 사람이 헷갈리므로 거절한다
  assert.match(register('chat', { next: MOTIONS.next }, [alone(motion('right', 2200))]).view.reason, /비슷합니다/);
  assert.equal(register('next', { next: MOTIONS.next }, takesOf('right')).view.phase, 'decide');
  assert.equal(register('chat', { next: MOTIONS.next }, takesOf('circle')).view.phase, 'decide');
});

test('한 번이 잘못되거나 다르면 그 번만 다시 한다', () => {
  const again = (takes) => { const { reg } = register('next', {}, takes); reg.next(); return reg.view(); };
  assert.deepEqual([again([takesOf('right')[0], alone(motion('right', 80))])].map((v) => [v.phase, v.take]), [['count', 2]]);
  assert.deepEqual([again([...takesOf('right').slice(0, 2), alone(motion('up'))])].map((v) => [v.phase, v.take]), [['count', 3]]);
});

// 거절되면 바로 다시 하는 사람. 녹화마다 takes를 차례로 하고, 끝났을 때의 거절 이유들과 등록을 돌려준다.
function persist(takes, { saved = {}, hands = [hand([0, 0])], plan = { ...STEPS, checkMs: 0 }, press = true } = {}) {
  const reg = createRegistration('next', saved, plan);
  const reasons = [];
  let n = -1;
  let from = 0;
  let key = '';
  for (let t = 0; t < 120000; t += FRAME) {
    const view = reg.view();
    if (view.phase !== key) {
      key = view.phase;
      from = t;
      if (key === 'take') n += 1;
      if (key === 'rejected') { reasons.push(view.reason); if (press) reg.next(); }
      if (key === 'checkReady') reg.next();
      if (key === 'decide' || n === takes.length) return { reg, reasons, view };
    }
    const list = view.phase === 'take' ? takes[n] : [];
    reg.step(t, list[(t - from) / FRAME] ?? hands);
  }
  return { reg, reasons, view: reg.view() };
}

test('하나가 달라도 앞에서 한 것은 남아, 서로 같은 세 번이 모이면 등록한다', () => {
  const [a, b, c] = takesOf('right');
  const other = alone(motion('up'));
  for (const takes of [[a, b, other, c], [a, other, b, c], [other, a, b, c], [a, other, b, other, c]]) {
    const { reg, reasons } = persist(takes);
    assert.ok(reg.samples(), '등록');
    assert.ok(reasons.every((r) => /서로 너무 다릅니다/.test(r)), `${reasons}`);
    // 다른 것은 섞이지 않는다
    assert.deepEqual(feed(createRecognizer({ next: reg.samples() }), alone(motion('right'))), ['next']);
    assert.deepEqual(feed(createRecognizer({ next: reg.samples() }), alone(motion('up'))), []);
  }
  const mixed = ['right', 'up', 'left', 'down', 'circle', 'rightThenDown'].map((name) => alone(motion(name)));
  assert.equal(persist(mixed).reg.samples(), null, '모두 다르면 등록하지 않는다');
});

test('크기가 조금씩 다른 세 번은 등록하지만, 셋이 서로 모두 같아야 한다', () => {
  const go = (far) => alone(motion('right').map(([x, y]) => [(x * far) / 3, y]));
  const { reg, reasons } = persist([go(3), go(1.9), go(2.4)]);
  assert.deepEqual(reasons, []);
  assert.deepEqual(feed(createRecognizer({ next: reg.samples() }), go(2.4)), ['next']);
  // 가운데 것이 양쪽과 같아도 양 끝이 서로 다르면 모자란다
  assert.equal(persist([go(1.6), go(3.2), go(2.3)]).reg.samples(), null);
});

test('짧은 모션은 화면 두세 개만큼 길이가 달라도 같은 모션이고, 긴 모션은 비율로 견준다', () => {
  const [sample] = quick('right');
  const same = (a, b) => sameMotion({ ...sample, ms: a }, { ...sample, ms: b });
  assert.equal(same(200, 360), true);
  assert.equal(same(1000, 1800), false);
});

test('거절된 뒤 손을 들고 있으면 저절로 다시 시작하고, 손이 없거나 다른 기능과 비슷하면 기다린다', () => {
  const bad = alone(motion('right', 80));
  const [a, b, c] = takesOf('right');
  assert.ok(persist([a, bad, b, c], { press: false }).reg.samples());
  assert.equal(persist([a, bad, b, c], { press: false, hands: [] }).view.phase, 'rejected');
  const near = persist([a, b, c, a], { press: false, saved: { chat: MOTIONS.next } });
  assert.equal(near.view.phase, 'rejected');
  assert.match(near.view.reason, /비슷합니다/);
});

// ---- 짧은 모션과 자연스러운 손 (E-1, E-2) ----

test('0.25초 모션도 등록되고, 쓸 때 알아보고, 저장한 뒤 다시 읽힌다', () => {
  for (const name of ['right', 'up', 'half']) {
    const samples = quick(name);
    assert.ok(samples, name);
    assert.deepEqual(unpack(pack({ next: samples })), { next: samples });
    for (const ms of [240, 280]) assert.deepEqual(feed(createRecognizer({ next: samples }), alone(motion(name, ms))), ['next'], `${name} ${ms}ms`);
    assert.deepEqual(feed(createRecognizer({ next: samples }), alone(motion('left', 240))), []);
  }
});

test('관절이 떨리고 가끔 한 화면을 엉뚱하게 봐도 멈춘 것을 알아채고, 천천히 흐르는 손은 멈췄다고 하지 않는다', () => {
  let seed = 3;
  const random = () => { seed = (seed * 16807) % 2147483647; return seed / 2147483647 - 0.5; };
  const shaky = (p, size) => hand(p).map(([x, y]) => [x + size * random(), y + size * random()]);
  const states = (at, every) => {
    const watch = createWatcher();
    return Array.from({ length: 90 }, (_, i) => watch(i * 33, [shaky(at(i), every && i % every === 0 ? 0.15 : 0.03)]).state).slice(20);
  };
  assert.ok(states(() => [0, 0]).every((s) => s === 'still'), '떨림');
  assert.ok(states(() => [0, 0], 12).filter((s) => s === 'still').length > 55, '가끔 엉뚱한 화면');
  assert.ok(states((i) => [i * 0.025, 0]).every((s) => s === 'moving'), '1초에 손 크기의 0.75만큼 흐름');
});

test('상품을 든 손이 조금 움직여도 크게 움직인 손의 모션을 등록한다', () => {
  const takes = takesOf('right').map((scenes) => scenes.map((hands, i) => [hand([ease(Math.min(1, Math.max(0, (i - 15) / 25))), 0], { at: [2, 0.7], shape: FIST }), ...hands]));
  const { reg } = register('next', {}, takes);
  assert.deepEqual(feed(createRecognizer({ next: reg.samples() }), alone(motion('right'))), ['next']);
});

// 녹화마다 모션을 하고 0.6초 멈춘 뒤 0.9초 동안 손을 되돌린다. 안내를 보고 0.6초 뒤에 시작한다.
const LOOPS = (u) => [2.2 * u + 0.9 * Math.sin(4 * Math.PI * u), 0.9 * (Math.cos(4 * Math.PI * u) - 1)]; // 돌며 오른쪽으로
const goAndReturn = (ms, { back = true, wait = 600, pause = 600, path = LOOPS } = {}) => (s) => {
  const [x, y] = path(Math.min(1, Math.max(0, (s - wait) / ms)));
  const left = back ? 1 - ease(Math.min(1, Math.max(0, (s - wait - ms - pause) / 900))) : 1;
  return [x * left, y * left];
};
// main과 other는 "지금!"부터 지난 시간(ms, 그 전 3초는 음수)에 손이 있는 자리를 준다. null이면 안 보인다.
function record(main, other = () => null) {
  const reg = createRegistration('next', {});
  let now = STEPS.countMs; // "지금!"이 나오는(나올) 시각
  let key = '';
  for (let t = 0; t < 60000; t += FRAME) {
    const { phase, take, reason } = reg.view();
    if (phase === 'rejected') return reason;
    if (phase === 'checkReady') return '등록';
    if (key !== phase + take) { key = phase + take; now = phase === 'count' ? t + STEPS.countMs : t; }
    const seen = [[main(t - now), { at: [0.4, 0.6] }], [other(t - now, t), { at: [1.6, 0.7], shape: FIST }]];
    reg.step(t, seen.filter(([p]) => p).map(([p, look]) => hand(p, look)));
  }
  throw new Error(`끝나지 않음: ${key}`);
}
const gone = (move, from, ms) => (s) => (s >= from && s < from + ms ? null : move(s));
const STILL = () => [0, 0];
const SWAY = (size) => (s, t) => [size * Math.sin(t / 120), 0.8 * size * Math.cos(t / 160)]; // 쉬지 않고 흔들리는 손
const NUDGE = (from) => (s) => [0.8 * ease(Math.min(1, Math.max(0, (s - from) / 700))), 0]; // 한 번 조금 움직이는 손

test('너무 긴 모션 뒤에 손을 되돌리면, 되돌린 움직임을 등록하지 않고 길다고 거절한다', () => {
  for (const ms of [3200, 3500, 4000]) {
    const move = goAndReturn(ms);
    const cases = {
      '한 손': [move],
      '되돌리지 않음': [goAndReturn(ms, { back: false })],
      '상품 든 손이 멈춰 있음': [move, STILL],
      '상품 든 손이 흔들림': [move, SWAY(0.5)],
      '상품 든 손이 모션보다 크게 흔들림': [move, SWAY(3)],
      '상품 든 손이 모션 중에 조금 움직임': [move, NUDGE(900)],
      '상품 든 손이 모션 뒤에 조금 움직임': [goAndReturn(ms, { back: false }), NUDGE(ms + 700)],
      '멈춘 뒤 손이 0.3초 사라졌다 돌아옴': [gone(move, 600 + ms + 100, 300)],
      '같음, 상품 든 손도 보임': [gone(move, 600 + ms + 100, 300), STILL],
      '일찍 시작함': [goAndReturn(ms, { wait: -900 })],
    };
    for (const [name, hands] of Object.entries(cases)) assert.match(record(...hands), /모션이 너무 길거나/, `${ms}ms, ${name}`);
  }
});

test('긴 모션 뒤에 손이 사라졌다 돌아와 더 크게 되돌려도 등록하지 않는다', () => {
  // 곧게 가는 4초 모션은 3.3초까지만 재므로 되돌리는 움직임의 폭이 더 크다.
  const move = goAndReturn(4000, { wait: 0, pause: 1100, path: (u) => [3 * u, 0] });
  for (const other of [undefined, STILL]) assert.match(record(gone(move, 4350, 250), other), /모션이 너무 길거나/);
});

test('시작을 놓쳤거나 너무 일찍 시작한 모션 뒤에 손을 되돌려도 되돌린 움직임을 등록하지 않는다', () => {
  for (const other of [undefined, STILL]) {
    assert.match(record(goAndReturn(1500, { wait: -900 }), other), /너무 일찍 시작했습니다/);
    for (const ms of [1500, 3500]) {
      for (const from of [480, 560, 600]) assert.notEqual(record(gone(goAndReturn(ms), from, 300), other), '등록', `${ms}ms, ${from}ms부터 안 보임`);
    }
  }
});

test('일찍 시작한 큰 모션 대신 상품을 든 손이 조금 움직인 것을 등록하지 않는다', () => {
  for (const ms of [1500, 3200, 4000]) {
    for (const from of [300, 600, 900]) {
      const nudge = (s) => [0.8 * ease(Math.min(1, Math.max(0, (s - from) / 400))), 0];
      assert.match(record(goAndReturn(ms, { wait: -900 }), nudge), /너무 일찍 시작했습니다|너무 길거나/, `${ms}ms, ${from}ms`);
    }
  }
});

// 천천히 해서 멈춘 손처럼 보이는 작은 모션. 0.6초 뒤에 시작하고, 한 뒤 pause만큼 멈췄다가 0.9초 동안 되돌린다.
const slow = (ms, pause, { back = true, wait = 600, backMs = 900 } = {}) => (s) => {
  const u = ease(Math.min(1, Math.max(0, (s - wait) / ms)));
  return back ? u * (1 - ease(Math.min(1, Math.max(0, (s - wait - ms - pause) / backMs)))) : u;
};
const lift = (u) => ({ p: [0, -0.8 * u] });
const grip = (u) => ({ p: [0, 0], shape: OPEN.map(([x, y], j) => [x + u * (FIST[j][0] - x), y + u * (FIST[j][1] - y)]) });
const SLOW = [['주먹 쥐기', grip, [2200, 2500, 2900]], ['0.8손 들기', lift, [2400, 2900]]];
// 한 번 녹화한 결과: 거절한 이유, 또는 받은 모션에서 가운뎃손가락 끝이 움직인 거리(위가 음수)
function recordShape(move, plan = {}) {
  const reg = createRegistration('next', {}, { ...STEPS, checkMs: 0, ...plan });
  let from = 0;
  let key = '';
  for (let t = 0; t < 60000; t += FRAME) {
    const { phase, take, reason } = reg.view();
    if (phase === 'rejected') return reason;
    if (phase === 'decide') return reg.samples().map(({ poses }) => poses.at(-1)[12][1] - poses[0][12][1]);
    if (phase === 'checkReady') reg.next();
    if (key !== phase + take) { key = phase + take; from = phase === 'count' ? t + STEPS.countMs : t; }
    const { p, shape, seen = true } = move(t - from);
    reg.step(t, seen ? [hand(p, { shape })] : []);
  }
  throw new Error('끝나지 않음');
}

test('느리고 작은 모션을 못 봤으면 뒤이어 손을 되돌린 움직임을 등록하지 않고 이유를 알린다', () => {
  const wrong = [];
  for (const [name, look, lengths] of SLOW) {
    for (const ms of lengths) {
      for (const pause of [500, 750, 1000]) {
        for (const lost of [false, true]) { // 멈춘 사이에 손을 0.3초 놓치기도 한다
          const at = slow(ms, pause);
          const got = recordShape((s) => ({ ...look(at(s)), seen: !(lost && s >= 600 + ms + 100 && s < 600 + ms + 400) }));
          const meant = Array.isArray(got) && got.every((d) => (look === grip ? d > 0 : d < 0));
          if (!meant && !/느리거나 작아서 .*더 크게 하거나 더 빠르게/.test(got)) wrong.push(`${name} ${ms}ms, ${pause}ms 멈춤, 놓침 ${lost}: ${got}`);
        }
      }
    }
  }
  // 손이 거꾸로 흘러 옮긴 거리가 짧으면, 모션 전의 자세로 되돌아온 것을 보고 알아챈다.
  const tiny = slow(2500, 700, { backMs: 400 });
  assert.match(recordShape((s) => ({ p: [0, 0.18 * Math.min(1, Math.max(0, s / 2500)) - 0.55 * tiny(s)] })), /느리거나 작아서 .*더 크게 하거나 더 빠르게/);
  assert.deepEqual(wrong, []);
});

test('느리고 작은 모션을 되돌리지 않아도 더 크게 하거나 빠르게 하라고 알리고, 손이 조금 흐른 것만으로는 거절하지 않는다', () => {
  const at = slow(2900, 0, { back: false });
  assert.match(recordShape((s) => grip(at(s))), /느리거나 작아서 .*더 크게 하거나 더 빠르게/);
  // 못 본 모션 뒤에 되돌리지 않고 손을 내려도 그것을 등록하지 않는다. 6초를 다 기다리지 않고 바로 알린다.
  const lower = (s) => ({ ...grip(at(s)), p: [0, 2.5 * ease(Math.min(1, Math.max(0, (s - 4200) / 900)))] });
  assert.match(recordShape(lower, { takeMs: 100000 }), /느리거나 작아서/);
  // 모션 전에 0.3손만큼 흐른 손, 흐른 만큼 덜 돌아오는 왕복 모션, "지금!"보다 0.4초 먼저 시작한 모션은 그대로 등록한다.
  const drift = (path, far) => (s) => { const [x, y] = path(Math.min(1, Math.max(0, (s - 1500) / 1000))); return [x + far * Math.min(1, Math.max(0, s / 1500)), y]; };
  assert.equal(record(drift(PATH.up, 0.3)), '등록');
  assert.equal(record(drift((u) => [PATH.rightAndBack(u)[0] - 0.25 * u, 0], 0.3)), '등록');
  assert.equal(record(goAndReturn(1000, { wait: -400, path: PATH.right })), '등록');
  // "지금!" 바로 전까지 손을 제자리로 옮긴 사람도 등록한다. 옮기던 도중의 자세를 모션 전의 자세로 보지 않는다.
  const right = goAndReturn(1000, { path: PATH.right });
  assert.equal(record((s) => (s < 0 ? [3 * Math.min(1, Math.max(0, (-360 - s) / 700)), 0] : right(s))), '등록');
  assert.equal(record((s) => (s < -450 ? [3, 0] : right(s))), '등록', '한 번에 옮김');
});

test('상품을 든 손이 흔들리거나 잠깐 사라져도 1.5초 모션을 등록한다', () => {
  for (const back of [false, true]) {
    const move = goAndReturn(1500, { back });
    const others = {
      '없음': undefined,
      '멈춰 있음': STILL,
      '작게 흔들림': SWAY(0.2),
      '흔들림': SWAY(0.5),
      '모션보다 크게 흔들림': SWAY(3),
      '모션 중에 먼저 조금 움직임': NUDGE(700),
      '"지금!" 전부터 크게 움직이다 멈춤': (s) => [5 * ease(Math.min(1, Math.max(0, (s + 900) / 1500))), 0],
      '멈춰 있다 0.3초 사라짐': gone(STILL, 900, 300),
      '흔들리다 0.3초 사라짐': (s, t) => (s >= 900 && s < 1200 ? null : SWAY(0.5)(s, t)),
    };
    for (const [name, other] of Object.entries(others)) assert.equal(record(move, other), '등록', `${name}, 되돌림 ${back}`);
    assert.equal(record(gone(move, -200, 300), STILL), '등록', '모션을 하기 전에 멈춘 손이 0.3초 사라짐');
  }
});

test('빠른 모션 도중에 손을 놓치면, 되돌린 움직임을 등록하지 않고 사라졌다고 거절한다', () => {
  // 사라지기 전과 돌아온 뒤에 보인 움직임은 아주 작다. 사라진 사이에 자리를 옮긴 것으로 알아챈다.
  const cases = [[600, 350], [600, 450], [800, 450], [800, 600], [1000, 600], [1600, 1300]]; // [모션의 길이, 가운데에서 놓친 시간]
  const wrong = [];
  for (const [ms, lose] of cases) {
    for (const path of [PATH.right, PATH.up]) {
      for (const back of [true, false]) {
        for (const other of [undefined, STILL, SWAY(0.5)]) {
          const got = record(gone(goAndReturn(ms, { path, back }), 600 + (ms - lose) / 2, lose), other);
          if (!/사라졌습니다/.test(got)) wrong.push(`${ms}ms 가운데 ${lose}ms, 되돌림 ${back}: ${got}`);
        }
      }
    }
  }
  assert.deepEqual(wrong, []);
});

test('멈춰 있던 손이 사라졌다 제자리로 돌아오거나, "지금!" 전에 내렸던 손을 다시 들면 모션을 등록한다', () => {
  assert.equal(record(gone(goAndReturn(1500, { wait: 1600 }), 0, 400), gone(STILL, 0, 400)), '등록', '두 손이 함께 사라짐');
  for (const other of [undefined, STILL, SWAY(0.5)]) {
    for (const lose of [300, 600, 1200]) assert.equal(record(gone(goAndReturn(1500, { wait: 1600 }), 0, lose), other), '등록', `${lose}ms 사라짐`);
    const raised = (s) => (s < -2000 ? [0, 0] : s < 0 ? null : [0, 2 * (1 - ease(Math.min(1, s / 500)))]); // 다시 들어 올린다
    const move = goAndReturn(1500, { wait: 1200 });
    assert.equal(record((s) => (s < 1200 ? raised(s) : move(s)), other), '등록', '다시 든 손');
    assert.equal(record((s) => (s < 0 ? null : s < 1200 ? raised(s) : move(s)), other), '등록', '"지금!" 뒤에 처음 든 손');
  }
});

// 거절된 뒤 손을 쉬지 않고 움직이다가 "지금!" stop(ms) 전에 그 자리에 멈추고 모션을 한다.
function recordAfterMoving(stop, move) {
  const reg = createRegistration('next', {});
  const wander = (t) => [2 * Math.sin(t / 310), 1.2 * Math.sin(t / 470)];
  let rejected = null; // 처음 거절된 시각
  let now = STEPS.countMs;
  let key = '';
  for (let t = 0; t < 60000; t += FRAME) {
    const { phase, take, reason } = reg.view();
    if (phase === 'checkReady') return '등록';
    if (key !== phase + take) {
      key = phase + take;
      now = phase === 'count' ? t + STEPS.countMs : t;
      if (phase === 'rejected') { if (rejected !== null) return reason; rejected = t; }
    }
    const moving = rejected === null ? 0 : Math.min(t, rejected + STEPS.retryMs + STEPS.countMs - stop) - rejected;
    const [x, y] = wander(moving);
    const [dx, dy] = rejected !== null && phase !== 'rejected' ? move(t - now) : [0, 0];
    reg.step(t, [hand([x + dx, y + dy], { at: [1, 0.8] })]);
  }
  throw new Error(`끝나지 않음: ${key}`);
}
test('거절된 뒤 손을 오래 움직이다가 "지금!" 바로 전에 멈춰도 정상 모션을 등록한다', () => {
  const wrong = [];
  for (const stop of [1200, 800, 600, 400]) {
    for (const [name, path] of Object.entries({ right: PATH.right, up: PATH.up, circle: PATH.circle })) {
      const got = recordAfterMoving(stop, goAndReturn(1000, { path }));
      if (got !== '등록') wrong.push(`${stop}ms 전에 멈춤, ${name}: ${got}`);
    }
  }
  assert.deepEqual(wrong, []);
});

test('상품을 든 손이 잠깐 사라졌다 돌아온 뒤 모션을 할 손을 처음 들어도 정상 모션을 등록한다', () => {
  const wrong = [];
  for (const lost of [-450, -300, -150]) {
    for (const up of [200, 450, 700]) {
      for (const lowered of [false, true]) { // 카운트다운 처음에는 들고 있다가 내린 손이기도 하다
        const move = goAndReturn(1000, { wait: up + 500, path: PATH.right });
        const got = record((s) => (s >= up || (lowered && s < -700) ? move(s) : null), gone(STILL, lost, 300));
        if (got !== '등록') wrong.push(`${lost}ms에 사라짐, ${up}ms에 듦, 내렸던 손 ${lowered}: ${got}`);
      }
    }
  }
  // 손을 든 바로 그 화면에서만 상품을 든 손이 안 보여도, 그 손이 옮겨 온 것으로 보지 않는다.
  const move = goAndReturn(1000, { wait: 900, path: PATH.right });
  const got = record((s) => (s >= 400 ? move(s) : null), gone(STILL, 400, FRAME));
  if (got !== '등록') wrong.push(`함께 바뀜: ${got}`);
  assert.deepEqual(wrong, []);
});

test('한 화면에서 손을 엉뚱한 자리로 잘못 봐도 정상 모션을 등록한다', () => {
  for (const at of [200, 1200, 1600]) { // 모션 전과 도중
    const move = goAndReturn(1500);
    const ghost = (s) => (s >= at && s < at + FRAME ? [-5, 3] : move(s));
    for (const other of [undefined, STILL]) assert.equal(record(ghost, other), '등록', `${at}ms`);
  }
});

// ---- 저장 (M-1, M-4) ----

test('저장한 모션을 다시 읽어도 그대로 알아본다', () => {
  const back = unpack(pack(MOTIONS));
  assert.deepEqual(back, MOTIONS);
  assert.deepEqual(feed(createRecognizer(back), alone(motion('circle'))), ['chat']);
  assert.deepEqual(unpack(null), {});
  assert.deepEqual(unpack(pack({})), {});
});

test('화면 간격이 고르지 않아도 등록된 모션은 언제나 다시 읽힌다', () => {
  // 가장 긴 길이(3초)에 가까운 모션은 화면이 언제 오느냐에 따라 재는 길이가 기준을 넘나든다.
  // 빠르기가 한결같은 두 바퀴: 천천히 시작하고 끝나는 모션은 그만큼 짧게 재어져 기준에 닿지 않는다.
  const twice = (u) => [1.2 * Math.sin(4 * Math.PI * u), 1.2 * Math.cos(4 * Math.PI * u) - 1.2];
  let seed = 7;
  const random = () => { seed = (seed * 16807) % 2147483647; return seed / 2147483647; };
  for (const [every, spread] of [[33, 8], [47, 15]]) {
    let accepted = 0;
    let refused = 0;
    for (let ms = 2800; ms <= 3100; ms += 20) {
      for (let n = 0; n < 10; n += 1) {
        const reg = createRegistration('next', {}, { ...STEPS, countMs: 1000, checkMs: 0 });
        let from = 0;
        let view = reg.view();
        for (let t = 0; !['rejected', 'decide'].includes(view.phase); t += every + spread * (2 * random() - 1)) {
          if (view.phase === 'checkReady') reg.next();
          if (view.phase !== 'take') from = t;
          reg.step(t, [hand(twice(Math.min(1, Math.max(0, (t - from - 600) / ms))))]);
          view = reg.view();
        }
        if (view.phase === 'rejected') { refused += 1; continue; }
        accepted += 1;
        const motions = { ...MOTIONS, next: reg.samples() };
        const lengths = `화면 간격 ${every}±${spread}ms, 모션 ${ms}ms, 잰 길이 ${motions.next.map((s) => s.ms)}`;
        assert.doesNotThrow(() => unpack(pack(motions)), lengths);
        assert.deepEqual(unpack(pack(motions)), motions, lengths);
      }
    }
    assert.ok(accepted > 20 && refused > 20, `기준의 양쪽을 모두 지나야 한다: 등록 ${accepted}, 거절 ${refused}`);
  }
});

test('3초에 가까운 모션은 등록되고 다시 읽혀 쓸 때 실행되며, 3초를 넘기면 길다고 거절한다', () => {
  // 빠르기가 한결같은 두 바퀴라 한 시간이 그대로 재어진다.
  const twice = (u) => [1.2 * Math.sin(4 * Math.PI * u), 1.2 * Math.cos(4 * Math.PI * u) - 1.2];
  const scene = (ms) => Array.from({ length: Math.ceil((ms + 1200) / FRAME) }, (_, i) => [hand(twice(Math.min(1, Math.max(0, (i * FRAME - 600) / ms))))]);
  const { reg } = register('next', {}, [2900, 2800, 2960].map(scene));
  const motions = unpack(pack({ ...MOTIONS, next: reg.samples() }));
  assert.ok(motions.next.every((s) => s.ms > 2700), `${motions.next.map((s) => s.ms)}`);
  assert.deepEqual(feed(createRecognizer(motions), scene(2900)), ['next']);
  const { view } = register('next', {}, [scene(3200)]);
  assert.equal(view.phase, 'rejected');
  assert.match(view.reason, /모션이 너무 길거나 .*3초 안에/);
});

test('저장하는 것은 기능 이름, 모션의 길이, 손 좌표 숫자뿐이다', () => {
  const data = JSON.parse(pack(MOTIONS));
  assert.deepEqual(Object.keys(data), ['version', 'motions']);
  assert.deepEqual(Object.keys(data.motions), ['next', 'chat', 'end']);
  for (const sample of Object.values(data.motions).flat()) {
    assert.deepEqual(Object.keys(sample), ['ms', 'poses']);
    assert.ok([sample.ms, ...sample.poses.flat(2)].every(Number.isFinite));
  }
});

test('읽을 수 없는 저장 값은 오류를 낸다', () => {
  const broken = (change) => { const data = JSON.parse(pack(MOTIONS)); change(data); return JSON.stringify(data); };
  const cases = ['', '{', 'null', '[]', '{}', '"글"',
    broken((d) => { d.version = 2; }),
    broken((d) => { d.motions.next = 'x'; }),
    broken((d) => { d.motions.next = null; }),
    broken((d) => { d.motions.next.pop(); }),
    broken((d) => { d.motions.next[0].ms = null; }),
    broken((d) => { d.motions.next[0].poses.pop(); }),
    broken((d) => { d.motions.next[0].poses[3].pop(); }),
    broken((d) => { d.motions.next[0].poses[3][2] = [1, 'x']; }),
    broken((d) => { d.motions.next[0].poses = d.motions.next[0].poses.map(() => d.motions.next[0].poses[0]); })];
  for (const text of cases) assert.throws(() => unpack(text), undefined, text.slice(0, 60));
});

// ---- 시험 세는 법 (M-4) ----

const PLAN_SMALL = { ...PLAN, tries: 2, restMs: 1000, restMaxMs: 3000, windowMs: 2000, talkMs: 10000 };
const IDLE = { fired: null, startedAt: null, state: 'still' };

// 안내를 보고 모션을 하는 사람을 흉내 낸다. act(view, 이 안내가 나온 뒤 지난 시간)가 그 화면에서 알아본 기능을 준다.
function perform(exam, act, { until = () => false, state = 'still' } = {}) {
  let key = '';
  let from = 0;
  for (let t = 0; t < 200000; t += FRAME) {
    const view = exam.view();
    if (view.phase === 'done' || until(view)) return;
    if (view.phase === 'ready') exam.ready();
    const now = `${view.phase}/${view.index}`;
    if (now !== key) { key = now; from = t; }
    const fired = act(view, t - from) ?? null;
    exam.step(t, { fired, startedAt: fired && t - 900, state });
  }
}
const follow = (view, ms) => (view.phase === 'go' && ms === 1200 ? view.target : null);
const cells = (r) => r.rows.map(({ target, tries, ok, wrong, early, medianMs }) => [target, tries, ok, wrong, early, medianMs]);

test('안내대로 하면 세 모션을 번갈아 정한 횟수만큼 성공으로 센다', () => {
  const exam = createExam(PLAN_SMALL);
  const asked = [];
  perform(exam, (view, ms) => {
    if (view.phase === 'go' && ms === 0) asked.push(view.target);
    return follow(view, ms);
  });
  assert.deepEqual(asked, ['next', 'chat', 'end', 'next', 'chat', 'end']);
  const r = exam.report();
  assert.equal(r.finished, true);
  assert.deepEqual(cells(r), [['next', 2, 2, 0, 0, 900], ['chat', 2, 2, 0, 0, 900], ['end', 2, 2, 0, 0, 900]]);
  assert.deepEqual(r.talk, { ms: 10000, counts: { next: 0, chat: 0, end: 0 } });
});

test('시간 안에 못 하면 실패이고, 다른 모션과 안내 전에 알아본 것은 따로 센다', () => {
  const exam = createExam(PLAN_SMALL);
  perform(exam, (view, ms) => {
    if (view.phase === 'go' && view.target === 'chat' && ms === 400) return 'end';
    if (view.phase === 'rest' && view.target === 'end' && ms === 400) return 'end';
    return null;
  });
  assert.deepEqual(cells(exam.report()), [['next', 2, 0, 0, 0, null], ['chat', 2, 0, 2, 0, null], ['end', 2, 0, 0, 2, null]]);
});

test('다른 손이 계속 움직여도 정한 시간이 지나면 다음 안내로 간다', () => {
  const exam = createExam(PLAN_SMALL);
  perform(exam, follow, { state: 'moving' });
  assert.equal(exam.report().finished, true);
});

test('평소처럼 설명할 때 잘못 알아본 수를 모션마다 센다', () => {
  const exam = createExam(PLAN_SMALL);
  perform(exam, (view, ms) => (view.phase === 'talk' ? { 2000: 'chat', 4000: 'chat', 6000: 'end' }[ms] : follow(view, ms)));
  assert.deepEqual(exam.report().talk.counts, { next: 0, chat: 2, end: 1 });
  assert.ok(reportText(exam.report()).includes('| 채팅 숨기기·보이기 | 2번 | 1번 이하 |'));
});

test('화면이 멈춘 동안은 설명한 시간으로 세지 않는다', () => {
  const exam = createExam(PLAN_SMALL);
  perform(exam, follow, { until: (view) => view.phase === 'talk' });
  exam.step(1_000_000, IDLE);
  exam.step(9_000_000, IDLE);
  assert.equal(exam.view().phase, 'talk');
  assert.ok(exam.report().talk.ms <= 400, `${exam.report().talk.ms}`);
});

test('도중에 멈추면 다 채우지 않았다고 적고, 실제로 잰 횟수와 시간을 적는다', () => {
  const trial = createExam(PLAN_SMALL);
  perform(trial, follow, { until: (view) => view.index === 4 && view.phase === 'go' });
  const text = reportText(trial.report());
  assert.match(text, /끝까지 하지 않음/);
  for (const part of ['| 다음 상품 | 2/2 | 2번 |', '| 채팅 숨기기·보이기 | 1/2 | 1번 |', '| 방송 종료 | 1/2 | 1번 |', '0초/10초']) assert.ok(text.includes(part), text);

  const talk = createExam(PLAN_SMALL);
  let talked = 0;
  perform(talk, (view, ms) => {
    if (view.phase === 'talk') talked = ms;
    return follow(view, ms);
  }, { until: () => talked >= 4000 });
  assert.match(reportText(talk.report()), /끝까지 하지 않음[\s\S]*4초\/10초/);
});

test('결과 글에는 조건, 횟수, 시간이 있고 손 좌표는 없다', () => {
  const exam = createExam(PLAN_SMALL);
  perform(exam, follow);
  const text = reportText(exam.report());
  for (const part of ['끝까지 함', '0.3초', '0.25~3초', '0.42 이하', '| 전체 | 6/6 | 6번 |', '0.90초', '10초/10초', '| 다음 상품 | 0번 | 0번 |']) {
    assert.ok(text.includes(part), `${part} 없음\n${text}`);
  }
  assert.doesNotMatch(JSON.stringify(exam.report()), /poses|sample/);
});

test('실제 시험은 모션마다 10번, 설명 5분이고 기준은 명세와 같다', () => {
  assert.equal(PLAN.tries, 10);
  assert.equal(PLAN.okMin, 8);
  assert.equal(PLAN.talkMs, 300000);
  assert.equal(createExam().view().total, 30);
  assert.equal(TAKES, 3);
  assert.deepEqual([CONFIG.minMs, CONFIG.maxMs], [250, 3000]);
  assert.deepEqual(ACTIONS.map(({ id, talkMax }) => [id, talkMax]), [['next', 0], ['chat', 1], ['end', 1]]);
});

test('페이지는 자기 주소 말고는 어디에도 연결하지 못한다', () => {
  // tasks-vision 라이브러리는 사용 지표를 구글로 보내고 끄는 옵션이 없다. 이 정책이 막는다.
  const html = readFileSync(new URL('./index.html', import.meta.url), 'utf8');
  const policy = html.match(/http-equiv="Content-Security-Policy"\s+content="([^"]+)"/)[1];
  assert.match(policy, /default-src 'self'/);
  assert.match(policy, /connect-src 'self'(;|$)/);
  assert.doesNotMatch(policy, /https?:|\*/);
});

// ---- 지나온 길 ----

const knuckle = (points) => points[9]; // 길은 가운뎃손가락 뿌리를 따라간다
const spot = (x, y = 0.6) => hand([0, 0], { at: [x, y] });

test('지나온 길은 손이 지나온 자리를 차례로 잇고, 1초가 지난 자리부터 사라진다', () => {
  const step = createTrails();
  let trails;
  for (let i = 0; i <= 50; i += 1) trails = step(i * FRAME, [spot(0.2 + i * 0.01)]);
  assert.equal(TRAIL_MS, 1000);
  assert.equal(trails.length, 1);
  assert.deepEqual(trails[0].map(({ at }) => at), Array.from({ length: 25 }, (_, n) => knuckle(spot(0.2 + (26 + n) * 0.01))));
  const ages = trails[0].map(({ age }) => age);
  assert.equal(ages.at(-1), 0);
  assert.ok(ages.every((age, n) => age < 1 && (n === 0 || age < ages[n - 1])), `${ages}`);
  // 손이 멈추면 1초 뒤에는 멈춘 자리만 남는다
  for (let i = 51; i <= 76; i += 1) trails = step(i * FRAME, [spot(0.7)]);
  assert.ok(trails[0].every(({ at }) => at[0] === knuckle(spot(0.7))[0]));
});

test('두 손의 길은 모델이 주는 순서가 바뀌어도 서로 이어지지 않는다', () => {
  const step = createTrails();
  for (let i = 0; i < 25; i += 1) {
    const hands = [spot(0.3 + i * 0.005), spot(1.1 - i * 0.005)];
    const trails = step(i * FRAME, i % 2 ? hands.reverse() : hands);
    assert.equal(trails.length, 2);
    for (const trail of trails) {
      assert.equal(trail.length, i + 1);
      assert.equal(new Set(trail.map(({ at }) => at[0] < 0.7)).size, 1);
    }
  }
});

test('손이 사라지면 길도 바로 사라지고, 다른 손의 길은 남는다', () => {
  const step = createTrails();
  for (let i = 0; i < 10; i += 1) step(i * FRAME, [spot(0.3 + i * 0.01), spot(1.1)]);
  assert.deepEqual(step(400, [spot(1.1)]).map((trail) => trail.length), [11]);
  assert.deepEqual(step(440, []), []);
});

test('한두 화면만 놓친 손은 길이 이어지고, 0.2초 넘게 사라졌거나 먼 자리에 나타난 손은 새로 시작한다', () => {
  for (const [away, x, length] of [[120, 0.45, 11], [CONFIG.lostMs, 0.45, 11], [240, 0.45, 1], [80, 1.2, 1]]) {
    const step = createTrails();
    for (let i = 0; i < 10; i += 1) step(i * FRAME, [spot(0.3 + i * 0.01)]);
    for (let t = FRAME; t < away; t += FRAME) assert.deepEqual(step(360 + t, []), []);
    assert.deepEqual(step(360 + away, [spot(x)]).map((trail) => trail.length), [length], `${away}ms, ${x}`);
  }
});

test('손 옆에 다른 손이 나타나면 원래 손의 길은 그대로이고, 나타난 손은 새로 시작한다', () => {
  const step = createTrails();
  for (let i = 0; i < 10; i += 1) step(i * FRAME, [spot(0.5)]);
  const trails = step(400, [spot(0.7), spot(0.5)]);
  assert.deepEqual(trails.map((trail) => [trail.length, trail.at(-1).at]), [[11, knuckle(spot(0.5))], [1, knuckle(spot(0.7))]]);
});

// ---- 손 기록 (R-1) ----

const RAISED = [hand([0, 0]), hand([1, 0], { shape: FIST })];

// 안내대로 끝까지(또는 until까지) 하는 사람을 흉내 낸다. 화면마다 본 안내를 모은다.
async function recordAll(file, until = () => false) {
  const recording = createRecording(file);
  const seen = [];
  for (let t = 1000; t < 1_000_000; t += FRAME) {
    const v = recording.view();
    if (v.phase === 'done' || v.error || until(v)) break;
    if (v.phase === 'ready') recording.ready();
    recording.step(t, t % 400 ? RAISED : [], 12.3456);
    seen.push(recording.view());
    if (t % 4000 === 0) await new Promise(setImmediate); // 저장이 그때그때 되게 한다
  }
  return { recording, seen, result: await recording.close() };
}
const memory = () => {
  const file = { text: '', start: async () => '자리', append: async (text) => { file.text += text; } };
  return file;
};
const rowsOf = (text) => text.trimEnd().split('\n').map((line) => JSON.parse(line));

test('손 기록은 한 모션을 10번 다 한 뒤 다음 모션으로 가고, 끝으로 2분 설명한다. 모두 5분쯤이다', async () => {
  const file = memory();
  const { seen, result } = await recordAll(file);
  const asked = seen.filter((v, i) => v.phase === 'go' && seen[i - 1].phase !== 'go').map((v) => [v.motion, v.try]);
  assert.deepEqual(asked, ACTIONS.flatMap(({ id }) => Array.from({ length: 10 }, (_, n) => [id, n + 1])));
  assert.equal(seen.filter((v, i) => v.phase === 'ready' && seen[i - 1]?.phase !== 'ready').length, 3); // 처음 준비는 첫 화면 전에 끝난다
  const talk = seen.filter((v) => v.phase === 'talk').length * FRAME;
  assert.ok(Math.abs(talk - 120000) <= FRAME, `설명 ${talk}`);
  assert.deepEqual([result.path, result.finished, result.error], ['자리', true, null]);
  assert.ok(result.savedMs > 270000 && result.savedMs < 310000, `모두 ${result.savedMs}`);
});

test('손 기록에는 시각, 손 좌표, 손을 찾은 시간, 안내한 것만 들어 있다', async () => {
  const file = memory();
  const { seen } = await recordAll(file);
  const rows = rowsOf(file.text);
  assert.equal(rows.length, seen.length); // 빠진 화면이 없다
  const phases = new Set(['ready', 'rest', 'go', 'talk', 'done']);
  rows.forEach((row, i) => {
    assert.deepEqual(Object.keys(row), ['t', 'hands', 'findMs', 'guide']);
    assert.equal(row.t, 1000 + i * FRAME);
    assert.equal(row.findMs, 12.3);
    assert.ok(row.hands.every((points) => points.length === 21 && points.every((p) => p.length === 2 && p.every(Number.isFinite))));
    assert.deepEqual(Object.keys(row.guide), ['phase', 'motion', 'try']);
    assert.ok(phases.has(row.guide.phase));
    assert.ok(row.guide.motion === null ? row.guide.try === null : ACTIONS.some(({ id }) => id === row.guide.motion) && row.guide.try >= 1 && row.guide.try <= RECORD_PLAN.tries);
  });
  assert.equal(rows.at(-1).guide.phase, 'done');
  // 규칙이 받은 좌표와 같아야 2단계에서 다시 넣어 볼 수 있다.
  const seenHands = rows.find((row) => row.hands.length).hands;
  seenHands.flat(2).forEach((x, i) => assert.ok(Math.abs(x - RAISED.flat(2)[i]) <= 0.00001));
});

test('도중에 그만두면 그때까지의 기록이 남고, 끝까지 한 것으로 치지 않는다', async () => {
  const file = memory();
  const { seen, result } = await recordAll(file, (v) => v.motion === 'chat' && v.try === 3);
  assert.equal(result.finished, false);
  assert.equal(result.error, null);
  assert.equal(rowsOf(file.text).length, seen.length);
  assert.notEqual(rowsOf(file.text).at(-1).guide.phase, 'done');
});

test('저장이 실패하면 바로 알 수 있고, 빈틈없는 앞부분만 남는다', async () => {
  const file = memory();
  const append = file.append;
  let n = 0;
  file.append = async (text) => { n += 1; if (n === 4) throw new Error('디스크가 찼다'); await append(text); };
  const { seen, result } = await recordAll(file);
  assert.equal(result.error.message, '디스크가 찼다');
  assert.equal(result.finished, false);
  assert.equal(n, 4); // 실패한 뒤에는 더 쓰지 않는다
  const rows = rowsOf(file.text);
  assert.deepEqual(rows.map((row) => row.t), rows.map((_, i) => 1000 + i * FRAME));
  assert.equal(result.savedMs, rows.at(-1).t - 1000);
  assert.ok(seen.length * FRAME < 12000, `${seen.length * FRAME}ms 뒤에 멈춤`);

  const none = await recordAll({ start: async () => { throw new Error('못 만든다'); }, append: async () => assert.fail('파일이 없는데 썼다') });
  assert.deepEqual([none.result.path, none.result.error.message, none.result.finished], [null, '못 만든다', false]);
});

test('서버는 정한 폴더의 새 파일에만 이어 쓰고, 다른 사이트의 요청과 다른 폴더는 거절한다', async (t) => {
  const out = join(mkdtempSync(join(tmpdir(), 'gesture-')), 'private');
  const server = createPage(out);
  await new Promise((done) => { server.listen(0, '127.0.0.1', done); });
  t.after(() => { server.close(); rmSync(join(out, '..'), { recursive: true }); });
  const home = `127.0.0.1:${server.address().port}`;
  const ask = (method, path, body = '', headers = {}) => new Promise((done, fail) => {
    const req = request({ host: '127.0.0.1', port: server.address().port, method, path, headers: { Host: home, Origin: `http://${home}`, ...headers } }, async (res) => {
      let text = '';
      for await (const part of res) text += part;
      done({ status: res.statusCode, type: res.headers['content-type'], text });
    });
    req.on('error', fail);
    req.end(body);
  });

  for (const headers of [{ Origin: 'http://example.com' }, { Origin: 'null' }, { Host: 'example.com', Origin: 'http://example.com' }]) {
    assert.equal((await ask('POST', '/gesture/recording', '', headers)).status, 403);
  }
  assert.equal(existsSync(out), false);

  const { name, path } = JSON.parse((await ask('POST', '/gesture/recording')).text);
  assert.equal(path, join(out, name));
  for (const line of ['1\n', '2\n']) assert.equal((await ask('POST', `/gesture/recording/${name}`, line)).status, 200);
  assert.equal(readFileSync(path, 'utf8'), '1\n2\n');
  assert.deepEqual(readdirSync(out), [name]);

  for (const bad of ['..%2F..%2Fx.jsonl', '..%5Cx.jsonl', 'x.jsonl', 'hand-1.txt']) assert.equal((await ask('POST', `/gesture/recording/${bad}`, 'x')).status, 404, bad);
  assert.equal((await ask('POST', `/gesture/recording/${name}`, 'x'.repeat(1_000_001))).status, 413);
  rmSync(path);
  assert.equal((await ask('POST', `/gesture/recording/${name}`, '3\n')).status, 500);
  assert.deepEqual(readdirSync(out), []); // 도중에 지운 파일을 뒷부분만으로 다시 만들지 않는다

  const page = await ask('GET', '/gesture/');
  assert.deepEqual([page.status, page.type], [200, 'text/html; charset=utf-8']);
  assert.equal((await ask('GET', '/gesture/page.mjs')).type, 'text/javascript');
  assert.equal((await ask('HEAD', '/models/gesture/none.task')).status, 404);
  for (const hidden of ['/README.md', '/', '/private/gesture/', '/gesture/..%2FREADME.md', '/gesture/..%5CREADME.md', '/gesture/%']) {
    assert.ok([400, 404].includes((await ask('GET', hidden)).status), hidden);
  }
  assert.equal((await ask('GET', '/gesture/', '', { Host: 'example.com' })).status, 403);
});
