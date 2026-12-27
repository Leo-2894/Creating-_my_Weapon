// 음성 파일 시험 페이지의 셈과 안내 글(LC-76). 실행: node --test tests/audio_check.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { readSound, before, result, spent } from '../audio_check/page.mjs';

const used = { used: 0, limit: 1200, rate: 0.0001667, least: 15, broken: false };
const none = { lines: 3, end: 0, warn: 0 };
const file = { arrayBuffer: async () => new ArrayBuffer(8) };
const context = (channels) => class {
  async decodeAudioData() {
    if (!channels) throw new Error('못 읽음');
    return { length: channels[0].length, numberOfChannels: channels.length, getChannelData: (i) => channels[i] };
  }
  close() {}
};

test('두 채널을 하나로 섞고 넘치는 소리를 자른다', async () => {
  const pcm = await readSound(file, context([[0, 1, 2, -2], [0, 0, 2, -2]]));
  assert.deepEqual([...pcm], [0, 16383, 32767, -32767]);
});

test('읽지 못하는 파일과 빈 소리는 오류다', async () => {
  await assert.rejects(readSound(file, context()));
  await assert.rejects(readSound(file, context([[]])));
});

test('시작하기 전에 길이와 금액을 알리고 상한을 넘으면 막는다', () => {
  assert.match(before(60, used).text, /길이 1분 0초, 예상 금액 약 0\.010달러/);
  assert.match(before(3, used).text, /0\.003달러\. 15초보다 짧은/);
  assert.equal(before(1200, used).ok, true);
  assert.equal(before(1200.1, used).ok, false);
  assert.equal(before(1, { ...used, used: 1190 }).ok, false);
  assert.equal(before(1, { ...used, broken: true }).ok, false);
  assert.match(spent({ ...used, used: 90 }), /1분 30초 씀\(약 0\.015달러\), 18분 30초 남음/);
});

test('끝까지 확인했을 때만 걸린 말이 없다고 한다', () => {
  assert.equal(result({ state: 'done' }, none).title, '걸린 말 없음');
  const others = [
    [{ state: 'done' }, { lines: 0, end: 0, warn: 0 }],
    [{ state: 'done' }, { lines: 3, end: 1, warn: 0 }],
    [{ state: 'done' }, { lines: 3, end: 0, warn: 1 }],
    [{ state: 'stopped', seconds: 4.2 }, none],
    [{ state: 'failed', why: '끊겼어요.' }, none],
  ];
  for (const [end, count] of others) {
    const { title, text } = result(end, count);
    assert.doesNotMatch(title + text, /걸린 말 없음/);
  }
  assert.match(result({ state: 'failed', why: '끊겼어요.' }, { lines: 3, end: 1, warn: 2 }).text, /끊겼어요\. 그 전까지 방송 끝남 1건, 경고만 2건/);
});
