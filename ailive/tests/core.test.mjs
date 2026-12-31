// 화면을 모르는 동작의 시험. 실행: node --test ailive/tests/core.test.mjs
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { opaqueBox } from '../web/core/image.mjs';
import { glide, pose } from '../web/core/stage.mjs';

test('투명한 가장자리를 뺀 네모', () => {
  const data = new Uint8Array(6 * 5 * 4);
  for (const [x, y] of [[2, 1], [4, 3]]) data[4 * (y * 6 + x) + 3] = 255;
  data[3] = 5; // 거의 투명한 점은 세지 않는다
  assert.deepEqual(opaqueBox(data, 6, 5), { x: 2, y: 1, w: 3, h: 3 });
  assert.equal(opaqueBox(new Uint8Array(16), 2, 2), null);
});

const FLAT = { x: 0, y: 0, tilt: 0, size: 1 };
const SAY = { at: 1000, ms: 200, mouth: '0900', face: 'happy', moves: { flat: [{ ...FLAT, pose: 'greet', s: 0.1 }, { ...FLAT, pose: 'bow', s: 0.3, tilt: 5 }], solid: [{ s: 1, nod: 7 }] } };

test('말하는 동안에만 입이 움직인다', () => {
  assert.equal(pose(SAY, 990).mouth, 0);
  assert.equal(pose(SAY, 1060).mouth, 1);
  assert.equal(pose(SAY, 1210).mouth, 0);
  assert.equal(pose(null, 5).talking, false);
});

test('모션의 자세를 차례로 하고, 끝나면 마지막 자세에 잠깐 머문 뒤 기본으로 돌아간다', () => {
  const at = (t) => pose(SAY, 1000 + t, () => true);
  assert.deepEqual([at(-1), at(0), at(99), at(100), at(900), at(1200)].map((p) => p.pose), ['idle', 'greet', 'greet', 'bow', 'bow', 'idle']);
  assert.equal(at(150).tilt, 5);
  assert.equal(at(50).solid.nod, 7);
  assert.equal(at(50).solid.turn, 0);
});

test('없는 자세는 기본 그림을 기울이는 것으로 대신한다', () => {
  assert.equal(pose(SAY, 1600, () => true).squash, 0);
  assert.ok(pose(SAY, 1600, () => false).squash > 0);
});

test('목표가 갑자기 바뀌어도 조금씩 다가간다', () => {
  const go = glide(80);
  assert.equal(go({ x: 0 }, 16).x, 0);
  let [last, most] = [0, 0];
  for (let i = 0; i < 100; i += 1) { const { x } = go({ x: 1 }, 16); most = Math.max(most, x - last); last = x; }
  assert.ok(most < 0.12 && last > 0.99);
});
