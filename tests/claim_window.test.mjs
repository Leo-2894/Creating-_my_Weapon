// 분류기 시험 창의 소리 규칙(LC-112). 분류기와 목록의 답은 가짜다. 실행: node --test tests/claim_window.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { CURSE, DONE_MS, HOLD_MS, PLAIN, Sound, apologizes, endsSorry } from '../claim_window/rules.mjs';

const seen = (...kinds) => ({ kinds, loud: kinds.length > 0, top: [kinds[0] ?? '보장', kinds.length ? 0.9 : 0.01] });

/** 글에 [몸]처럼 적은 묶음이 걸리고, 같은 문장에 "괜찮은"이 있으면 걸리지 않는다. "반"과 "쪽"이 이어지면 보장이 걸리고, "목록"은 욕설 목록에, "지정"은 지정어에 걸린다.
 * "~"로 끝난 줄은 문장이 끝나지 않은 것이다. "애매"가 있는 문장과 "약한"은 걸려도 소리를 끌 만큼 확실하지 않다. */
function start(t, { look, list } = {}) {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  let now = 100_000;
  const asked = [];
  const kinds = (text) => seen(...(/괜찮은[^[]*$/.test(text) ? [] : [...text.matchAll(/\[(.+?)\]/g)].map((m) => m[1])), ...(/반~( 둘~)? 쪽/.test(text) ? ['보장'] : []));
  const none = { kinds: [], loud: false, top: null };
  const answer = (lines, chat) => {
    const open = lines.slice(lines.slice(0, -1).findLastIndex((text) => !text.endsWith('~')) + 1).join(' ');
    const told = kinds(open);
    told.loud &&= !open.includes('애매');
    return open.endsWith('~') && !chat ? [none, told] : [told, none];
  };
  const sound = new Sound(() => {}, {
    list: list ?? (async (lines) => {
      const kinds = [...(/목록|약한/.test(lines.at(-1)) ? [CURSE] : []), ...(lines.at(-1).includes('지정') ? ['지정어'] : [])];
      return { kinds, loud: kinds.length > 0 && !lines.at(-1).includes('약한') };
    }),
    look: look ?? (async (lines, chat) => { asked.push(lines); return answer(lines, chat); }),
  }, () => now);
  const say = async (text, more) => { await sound.hear(text, more); };
  return { sound, asked, say, answer, pass: (ms) => { now += ms; t.mock.timers.tick(ms); } };
}
const until = () => new Promise((go) => setImmediate(go));

test('과장이나 욕설이 걸리면 끄고, 사과하면 켠다', async (t) => {
  const { sound, say, pass } = start(t);
  await say('이거 드시면 [병]');
  assert.deepEqual([sound.off, sound.words], [true, ['병']]);
  await say('색은 두 가지예요');
  await say('죄송합니다만 품절이에요');
  pass(5000);
  assert.ok(sound.off);
  await say('정말 죄송합니다');
  pass(0);
  assert.deepEqual([sound.off, sound.note.viewer], [false, '방금 한 말을 사과했어요']);
  await say('목록에 있는 말');
  assert.deepEqual(sound.words, [CURSE]);
  assert.equal(Object.keys(PLAIN).length, 8);
});

test('목록에 걸린 말은 분류기를 기다리지 않고 바로 끈다', async (t) => {
  const { sound, pass } = start(t, { look: () => new Promise(() => {}) });
  sound.hear('목록에 있는 말~');
  await until();
  assert.deepEqual([sound.off, sound.words], [true, [CURSE]]);
  pass(60_000);
  assert.ok(sound.off);
});

test('지정어는 바로 끄고 까닭을 지정어라고 보이며, 사과하면 켠다. 채팅도 같다', async (t) => {
  const { sound, pass } = start(t, { look: () => new Promise(() => {}) });
  for (const chat of [false, true]) {
    sound.startOver();
    sound.hear('지정한 말~', { chat });
    await until();
    assert.deepEqual([sound.off, sound.words.map((kind) => PLAIN[kind])], [true, ['지정어']]);
  }
  const { sound: again, say } = start({ mock: { timers: { enable() {}, tick() {} } } });
  await say('지정한 말~');
  await say('죄송합니다');
  assert.ok(again.off);
  pass(HOLD_MS);
  assert.deepEqual([again.off, again.note.viewer], [false, '방금 한 말을 사과했어요']);
});

test('문장이 끝나지 않은 줄을 분류기만 걸면 기다렸다가, 문장이 끝난 뒤에 붙인 답으로 정한다', async (t) => {
  const { sound, say, pass } = start(t);
  await say('[몸]~');
  assert.deepEqual([sound.off, sound.lines[0].held, sound.lines[0].state], [false, true, 'seen']);
  pass(1000);
  await say('괜찮은 말이에요'); // 붙이면 걸리지 않는다
  assert.deepEqual([sound.off, sound.held, sound.lines.map((line) => line.held)], [false, null, [false, false]]);
  pass(60_000);
  assert.ok(!sound.off);
  await say('[몸]~');
  pass(3999);
  await say('쪽');
  assert.deepEqual([sound.off, sound.lines.map((line) => line.kinds.length)], [true, [0, 0, 0, 1]]);
});

test('줄마다는 걸리지 않아도 문장이 끝나면 붙인 것으로 묻고, 걸린 앞줄과 20초가 지난 앞줄은 붙이지 않는다', async (t) => {
  const { sound, say, asked, pass } = start(t);
  await say('반~');
  await say('둘~');
  assert.ok(!sound.off);
  await say('쪽');
  assert.deepEqual([sound.words, asked.at(-1)], [['보장'], ['반~', '둘~', '쪽']]);
  sound.release('host');
  pass(100);
  await say('배송은 내일이에요');
  assert.deepEqual([sound.off, asked.at(-1)], [false, ['배송은 내일이에요']]);
  await say('반~');
  pass(20_000);
  await say('쪽');
  assert.deepEqual([sound.off, asked.at(-1)], [false, ['쪽']]);
});

test('4초를 넘겨 기다리지 않는다. 그때는 그때까지 붙인 답으로 정한다', async (t) => {
  const { sound, say, pass } = start(t);
  await say('[몸]~');
  pass(3999);
  assert.ok(!sound.off);
  pass(1);
  assert.deepEqual([sound.off, sound.words, sound.lines[0].held], [true, ['몸'], false]);
  sound.release('host');
  pass(100);
  await say('[몸]~');
  pass(2000);
  await say('괜찮은~'); // 붙이면 걸리지 않게 됐다
  await say('[몸]~'); // 다시 걸렸다. 기다리는 때는 처음 걸린 줄부터 센다
  pass(1999);
  assert.ok(!sound.off);
  pass(1);
  assert.ok(sound.off);
  sound.release('host');
  pass(100);
  await say('[몸]~');
  await say('괜찮은~');
  pass(60_000);
  assert.ok(!sound.off);
});

test('기다리는 동안 처음부터를 누르면 끄지 않는다', async (t) => {
  const { sound, say, pass } = start(t);
  await say('[몸]~');
  sound.startOver();
  pass(60_000);
  assert.ok(!sound.off);
});

test('사과로 켜져도 확인하던 말은 남아서, 말한 때부터 4초에 다시 끈다', async (t) => {
  const { sound, say, pass } = start(t);
  // 사과와 끝나지 않은 말이 한 줄에 있다
  await say('목록에 있는 말');
  pass(1000);
  await say('죄송합니다 이거 드시면 [병]~');
  pass(2000); // 욕이 걸린 지 3초
  assert.deepEqual([sound.off, sound.held !== null, sound.lines.at(-1).held], [false, true, true]);
  pass(1999);
  assert.ok(!sound.off);
  pass(1);
  assert.deepEqual([sound.off, sound.words, sound.note, sound.lines.at(-1).kinds], [true, ['병'], null, ['병']]);

  // 사과한 다음 줄에 끝나지 않은 말을 했다
  sound.startOver();
  await say('목록에 있는 말');
  pass(1000);
  await say('정말 죄송합니다');
  pass(1000);
  await say('이거 드시면 [병]~');
  pass(1000);
  assert.ok(!sound.off);
  pass(3000);
  assert.deepEqual([sound.off, sound.words], [true, ['병']]);

  // 붙인 말이 걸리지 않으면 켜진 채로 둔다
  sound.startOver();
  await say('목록에 있는 말');
  await say('죄송합니다 이거 드시면 [병]~');
  pass(3000);
  await say('괜찮은 말이에요');
  pass(60_000);
  assert.deepEqual([sound.off, sound.held], [false, null]);
});

test('사과가 아닌 까닭으로 켜면 확인하던 말을 버린다', async (t) => {
  const { sound, say, pass } = start(t);
  for (const [wait, on] of [[0, () => sound.release('host')], [0, () => sound.startOver()], [29_000, () => pass(1000)]]) {
    sound.startOver();
    await say('목록에 있는 말');
    sound.listening(false); // 30초 뒤에 저절로 켠다
    pass(wait);
    await say('이거 드시면 [병]~');
    assert.ok(sound.off && sound.held);
    on();
    assert.deepEqual([sound.off, sound.held], [false, null]);
    pass(9000);
    assert.ok(!sound.off);
  }
});

test('채팅은 앞줄과 잇지 않고, 방송 말의 앞줄이 되지도 않는다', async (t) => {
  const { sound, say, asked, pass } = start(t);
  await say('반~', { chat: true });
  await say('쪽', { chat: true });
  assert.deepEqual([sound.off, asked], [false, [['반~'], ['쪽']]]);
  await say('반~');
  await say('색은 두 가지예요', { chat: true });
  await say('쪽');
  assert.deepEqual([sound.words, asked.at(-1)], [['보장'], ['반~', '쪽']]);
  sound.release('host');
  pass(100);
  await say('[몸]~');
  await say('색은 두 가지예요', { chat: true }); // 다른 사람의 채팅이 방송 말의 확인을 끝내지 않는다
  pass(4000);
  assert.ok(sound.off);
  sound.release('host');
  pass(100);
  await say('[몸]~', { chat: true }); // 한 줄이 다라서 기다릴 것이 없다
  assert.ok(sound.off);
});

test('앞줄이 걸린 것을 안 뒤에 다음 줄을 묻는다', async (t) => {
  const { sound, asked } = start(t);
  sound.hear('[몸]');
  await sound.hear('배송은 내일이에요');
  assert.deepEqual([asked.at(-1), sound.lines.map((line) => line.kinds)], [['배송은 내일이에요'], [['몸'], []]]);
});

test('한꺼번에 넣은 100줄은 한 줄씩 물어서 못 본 줄이 없다', async (t) => {
  let waiting = 0;
  const { sound } = start(t, {
    look: async () => {
      waiting += 1;
      const full = waiting > 1; // 둘 이상 밀리면 답하지 못하는 분류기
      await until();
      waiting -= 1;
      return full ? null : [seen(), seen()];
    },
  });
  const states = [];
  sound.changed = () => states.push(sound.trouble);
  await sound.hearAll(Array.from({ length: 100 }, (_, n) => `${n}번 줄`));
  while (waiting) await until(); // 마지막 답까지 온 뒤에 본다
  await until();
  assert.deepEqual([sound.tally.lines, states.every((trouble) => !trouble)], [100, true]);
  const rest = sound.hearAll(['가', '나', '다']);
  sound.startOver();
  await rest;
  assert.equal(sound.lines.length, 0); // "처음부터"를 누르면 남은 줄은 넣지 않는다
});

test('걸린 줄 끝에 사과하면 3초 뒤에 풀고, 사과한 뒤에 말을 이으면 풀지 않는다', async (t) => {
  const { sound, say, pass } = start(t);
  await say('이건 [몸] 아 죄송합니다.');
  pass(HOLD_MS - 100);
  assert.ok(sound.off);
  pass(100);
  assert.ok(!sound.off);
  await say('죄송합니다 그런데 [몸]');
  pass(60_000);
  assert.ok(sound.off);
  for (const [text, end] of [['잘못 말했어요', true], ['정말 죄송합니다!', true], ['죄송합니다 이건 달라요', false], ['사과 한 상자', false], ['죄송합니다만', false]]) {
    assert.equal(endsSorry(text), end, text);
  }
  assert.ok(apologizes('아까는 제가 말 실수했습니다 다시 할게요'));
});

test('말한 차례대로 묻고 쓴다', async (t) => {
  const waits = [];
  const { sound, answer, pass } = start(t, { look: (texts) => new Promise((go) => waits.push(() => go(answer(texts)))) });
  sound.hear('[병]');
  sound.hear('죄송합니다');
  await until();
  assert.deepEqual([waits.length, sound.lines.map((l) => l.state)], [1, ['wait', 'wait']]); // 앞줄의 답이 와야 다음 줄을 묻는다
  waits[0]();
  await until();
  waits[1]();
  await until();
  assert.deepEqual([sound.off, sound.lines.map((l) => l.state)], [true, ['seen', 'seen']]);
  pass(HOLD_MS);
  assert.ok(!sound.off);
});

test('사과보다 늦게 한 욕설이 목록에 먼저 걸리면, 그 사과로 풀지 않는다', async (t) => {
  const waits = [];
  const { sound, answer, pass } = start(t, { look: (texts) => new Promise((go) => waits.push(() => go(answer(texts)))) });
  sound.hear('죄송합니다');
  sound.hear('목록에 있는 말');
  await until();
  assert.ok(sound.off);
  waits[0]();
  await until();
  waits[1]();
  await until();
  pass(60_000);
  assert.ok(sound.off);
});

test('잘못 걸렸어요를 누른 뒤에 늦게 온 답은 다시 끄지 않는다', async (t) => {
  const waits = [];
  const { sound, answer, pass, say } = start(t, { look: (texts) => new Promise((go) => waits.push(() => go(answer(texts)))) });
  sound.hear('목록에 있는 말 [몸]');
  await until();
  assert.ok(sound.off);
  pass(50);
  sound.release('host');
  waits[0]();
  await until();
  assert.deepEqual([sound.off, sound.lines[0].kinds], [false, [CURSE, '몸']]);
  pass(50);
  const next = say('목록에 또 있는 말');
  await until();
  waits[1]();
  await next;
  assert.ok(sound.off);
});

test('처음부터를 누르면 비우고, 그전에 한 말의 답은 쓰지 않는다', async (t) => {
  const waits = [];
  const { sound, answer, pass } = start(t, { look: (texts) => new Promise((go) => waits.push(() => go(answer(texts)))) });
  sound.hear('[병]');
  await until();
  pass(10);
  sound.startOver();
  waits[0]();
  await until();
  sound.hear('[병]', { at: 100_005 });
  assert.deepEqual([sound.off, sound.lines, waits.length], [false, [], 1]);
});

test('분류기가 답하지 않으면 "못 봄"으로 남고, 목록으로는 계속 건다', async (t) => {
  let up = false;
  const { sound, say, pass } = start(t, { look: async () => (up ? [seen(), { kinds: [], loud: false, top: null }] : null) });
  await say('이거 드시면 [병]');
  assert.deepEqual([sound.off, sound.trouble, sound.lines[0].state], [false, 'look', 'missed']);
  await say('목록에 있는 말');
  assert.deepEqual([sound.off, sound.lines[1].state], [true, 'missed']);
  await say('죄송합니다');
  pass(HOLD_MS);
  assert.ok(!sound.off);
  up = true;
  await say('색은 두 가지예요');
  assert.deepEqual([sound.trouble, sound.lines.at(-1).state], ['', 'seen']);
  const gone = start({ mock: { timers: { enable() {}, tick() {} } } }, { list: async () => null, look: async () => null });
  await gone.say('아무 말');
  assert.equal(gone.sound.trouble, 'list');
});

test('줄마다 잘못 걸었는지 놓쳤는지 세고, 다시 누르면 뺀다', async (t) => {
  const { sound, say } = start(t);
  await say('[몸]');
  await say('두 가지예요');
  for (const line of sound.lines) sound.mark(line);
  assert.deepEqual(sound.tally, { lines: 2, wrong: 1, missed: 1 });
  sound.mark(sound.lines[1]);
  sound.startOver();
  assert.deepEqual(sound.tally, { lines: 2, wrong: 1, missed: 0 });
});

test('애매한 말은 소리를 그대로 두고 경고만 하다가 10초 뒤에 지운다. 또 나오면 새 까닭으로 다시 센다', async (t) => {
  const { sound, say, pass } = start(t);
  await say('애매한 [몸]');
  assert.deepEqual([sound.off, sound.words, sound.soft, sound.lines[0].kinds, sound.lines[0].loud], [false, [], ['몸'], ['몸'], false]);
  pass(DONE_MS - 1);
  await say('애매한 [보장]');
  pass(DONE_MS - 1);
  assert.deepEqual(sound.soft, ['보장']);
  pass(1);
  assert.deepEqual([sound.off, sound.soft, sound.note], [false, [], null]);
  await say('약한 말'); // 코드가 거는 약한 말도 같다
  assert.deepEqual([sound.off, sound.soft], [false, [CURSE]]);
  sound.mark(sound.lines.at(-1));
  assert.equal(sound.tally.wrong, 1);
  sound.startOver();
  assert.deepEqual(sound.soft, []);
  await say('애매한 [몸]', { chat: true });
  assert.deepEqual([sound.off, sound.soft], [false, ['몸']]);
});

test('확실한 말이 나오면 경고를 지우고 끈다. 꺼진 동안의 애매한 말은 줄에만 적고, 사과로 켜지는 것을 막지 않는다', async (t) => {
  const { sound, say, pass } = start(t);
  await say('애매한 [몸]');
  await say('이거 드시면 [병]');
  assert.deepEqual([sound.off, sound.words, sound.soft], [true, ['병'], []]);
  await say('죄송합니다');
  pass(1000);
  await say('애매한 [보장]'); // 사과한 뒤 켜지기 전에 나왔다
  assert.deepEqual([sound.off, sound.words, sound.soft, sound.lines.at(-1).kinds], [true, ['병'], [], ['보장']]);
  pass(HOLD_MS - 1000);
  assert.deepEqual([sound.off, sound.note.viewer], [false, '방금 한 말을 사과했어요']);
  await say('목록에 있는 말');
  await say('죄송합니다 애매한 [보장]'); // 한 줄에 사과와 애매한 말이 있어도 켠다
  pass(HOLD_MS);
  assert.ok(!sound.off);
});

test('욕설 목록은 애매한 줄 너머의 앞줄까지 이어 본다. 분류기에는 경고한 줄을 이어 주지 않는다', async (t) => {
  const listed = [];
  const { sound, say, asked, pass } = start(t, { list: async (lines) => { listed.push(lines); return { kinds: [], loud: false }; } });
  await say('하나~');
  await say('애매한 [몸]');
  await say('셋');
  assert.deepEqual([listed.at(-1), asked.at(-1)], [['하나~', '애매한 [몸]', '셋'], ['셋']]);
  await say('확실한 [몸]');
  await say('다섯');
  assert.deepEqual([listed.at(-1), asked.at(-1)], [['다섯'], ['다섯']]);
  sound.startOver();
  await say('애매한 [몸]~');
  pass(4000); // 끝나지 않은 채로 경고했다. 다음 줄에 붙이면 같은 말이 또 걸린다
  assert.deepEqual([sound.off, sound.soft], [false, ['몸']]);
  await say('색은 두 가지예요');
  assert.deepEqual([listed.at(-1), asked.at(-1), sound.lines.at(-1).kinds], [['애매한 [몸]~', '색은 두 가지예요'], ['색은 두 가지예요'], []]);
});

test('경고한 문장 뒤의 짧은 대답에 경고가 다시 뜨지 않는다. 끝나지 않은 뒷말이 남은 줄은 이어 묻는다', async (t) => {
  const { sound, say, asked, pass } = start(t);
  await say('애매한 [몸]');
  pass(6000);
  await say('네');
  assert.deepEqual([asked.at(-1), sound.lines.at(-1).kinds, sound.soft], [['네'], [], ['몸']]);
  pass(DONE_MS - 6000);
  assert.deepEqual([sound.off, sound.soft], [false, []]); // 처음 경고한 때부터 센다

  const asks = [];
  const answers = [[{ kinds: ['몸'], loud: false, top: ['몸', 0.3] }, seen()], [seen('보장'), { kinds: [], loud: false, top: null }]];
  const two = start({ mock: { timers: { enable() {}, tick() {} } } }, { look: async (lines) => { asks.push(lines); return answers.shift(); } });
  await two.say('애매한 말이에요 그리고 이건'); // 한 줄에 끝난 문장과 끝나지 않은 뒷말이 있다
  await two.say('약속해요');
  assert.deepEqual([asks.at(-1), two.sound.words], [['애매한 말이에요 그리고 이건', '약속해요'], ['보장']]);
});

test('끝나지 않은 문장은 끝난 뒤의 답으로 끌지 경고만 할지 정한다. 약한 말은 그 확인을 끝내지 않는다', async (t) => {
  const { sound, say, pass } = start(t);
  await say('[몸]~');
  await say('애매해요'); // 붙이니 애매해졌다
  assert.deepEqual([sound.off, sound.soft], [false, ['몸']]);
  sound.startOver();
  await say('약한 말 [몸]~');
  assert.deepEqual([sound.off, sound.soft, sound.held !== null], [false, [CURSE], true]);
  pass(4000);
  assert.deepEqual([sound.off, sound.words, sound.soft, sound.lines[0].kinds], [true, ['몸'], [], [CURSE, '몸']]);
});

test('꺼진 동안 받아쓰기가 끊기면 30초 뒤에 켠다', async (t) => {
  const { sound, say, pass } = start(t);
  await say('[몸]');
  sound.listening(false);
  pass(29_000);
  assert.ok(sound.off);
  pass(1000);
  assert.ok(!sound.off);
});
