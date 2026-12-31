// 발표용 창의 지정 단어와 소리 규칙(LC-108). 실행: node --test tests/word_mute.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { Sound, find } from '../word_mute/rules.mjs';

const CAUGHT = ['나쁜말', '나쁜 말', '나쁜말을 했어요', '나쁜말이에요.', '이건 나쁜말이야', '나쁜 말은 하지 마세요', '나쁜말도 해요', '“나쁜말”이라고 했어요', '나쁜말, 죄송합니다', '기분 나쁜  말까지 들었어요'];
const CLEAN = [
  '안녕하세요 반갑습니다', '이 패딩은 정말 가벼워요', '색은 두 가지예요', '오늘만 삼만 구천 원이에요', '나쁜 냄새가 안 나요',
  '나쁜 말투가 아니라 친절한 상담이에요', '말이 필요 없는 가방이에요', '예쁜 말로 후기를 남겨 주세요', '바쁜 말일에도 배송해 드려요', '나쁘지 않은 가격이에요',
  '말씀하신 색상은 품절이에요', '연말 선물로 좋아요', '주말에도 보내 드려요', '거짓말 아니고 진짜 부드러워요', '양말 세 켤레를 드려요',
  '나쁜 성분을 뺐어요', '좋은 말만 써 주셨네요', '몸에 나쁜 것은 넣지 않았어요', '정말 잘 나온 제품이에요', '아이가 써도 나쁜 점이 없어요',
];

test('지정 단어는 띄어쓰기와 조사가 달라도 건다', () => {
  assert.equal(CAUGHT.length, 10);
  for (const text of CAUGHT) assert.deepEqual(find(text).map((each) => each.word), ['나쁜말'], text);
});

test('멀쩡한 판매 말은 걸지 않는다', () => {
  assert.equal(CLEAN.length, 20);
  for (const text of CLEAN) assert.deepEqual(find(text), [], text);
});

function start(t) {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  let now = 100_000;
  const sound = new Sound(() => {}, () => now);
  return { sound, pass: (ms) => { now += ms; t.mock.timers.tick(ms); } };
}

test('걸리면 끄고 사과하면 켠다. 판매 말에 든 "죄송"으로는 켜지 않는다', (t) => {
  const { sound, pass } = start(t);
  sound.hear('이건 나쁜말이에요');
  assert.deepEqual([sound.off, sound.words], [true, ['나쁜말']]);
  pass(5000);
  for (const text of ['죄송합니다만 품절이에요', '사과 한 상자예요', '이 옷은 가벼워요']) {
    sound.hear(text);
    pass(5000);
    assert.ok(sound.off, text);
  }
  sound.hear('정말 죄송합니다');
  pass(0);
  assert.deepEqual([sound.off, sound.note.viewer], [false, '방금 한 말을 사과했어요']);
  pass(10_000);
  assert.equal(sound.note, null);
});

test('바로 이어 사과해도 경고가 3초 보인 뒤에 풀린다', (t) => {
  const { sound, pass } = start(t);
  sound.hear('나쁜말이에요. 죄송합니다');
  pass(2900);
  assert.ok(sound.off);
  pass(100);
  assert.ok(!sound.off);
});

test('사과한 뒤에 또 걸리는 말을 하면 풀지 않는다', (t) => {
  const { sound, pass } = start(t);
  sound.hear('죄송합니다 나쁜말');
  pass(60_000);
  assert.ok(sound.off);
  sound.hear('나쁜말 죄송합니다');
  pass(1000);
  sound.hear('나쁜말');
  pass(60_000);
  assert.ok(sound.off);
});

test('받아쓰기가 단어를 두 줄로 나눠도 걸고, 같은 말을 두 번 걸지는 않는다', (t) => {
  const { sound } = start(t);
  sound.hear('이건 나쁜');
  assert.ok(!sound.off);
  sound.hear('말이에요');
  assert.ok(sound.off);
  sound.release('host');
  sound.hear('나쁜말이에요');
  sound.release('host');
  sound.hear('색은 두 가지예요');
  assert.ok(!sound.off);
});

test('직접 친 글은 받아 적은 앞줄과 잇지 않는다', (t) => {
  const { sound } = start(t);
  sound.hear('이건 나쁜');
  sound.hear('말이에요', { typed: true });
  assert.ok(!sound.off);
});

test('잘못 걸렸어요는 바로 켜고 시청자에게 사과했다고 하지 않는다', (t) => {
  const { sound } = start(t);
  sound.hear('나쁜말');
  sound.release('host');
  assert.deepEqual([sound.off, sound.note.viewer], [false, '']);
});

test('처음부터를 누르면 비우고, 그전에 한 말이 늦게 와도 쓰지 않는다', (t) => {
  const { sound, pass } = start(t);
  sound.hear('나쁜말 죄송합니다');
  pass(1000);
  sound.startOver();
  assert.deepEqual([sound.off, sound.lines, sound.note], [false, [], null]);
  sound.hear('나쁜말', { at: 100_500 });
  pass(5000);
  assert.deepEqual([sound.off, sound.lines, sound.note], [false, [], null]);
  sound.hear('나쁜말');
  assert.ok(sound.off);
});

test('꺼진 동안 받아쓰기가 끊기면 30초 뒤에 켜고, 다시 이으면 켜지 않는다', (t) => {
  const { sound, pass } = start(t);
  sound.hear('나쁜말');
  sound.listening(false);
  pass(20_000);
  sound.listening(true);
  pass(60_000);
  assert.ok(sound.off);
  sound.listening(false);
  pass(30_000);
  assert.ok(!sound.off);
});
