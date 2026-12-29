// 화면을 모르는 동작의 시험. 실행: node --test ailive/tests/core.test.mjs
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { opaqueBox } from '../web/core/image.mjs';
import { pose } from '../web/core/stage.mjs';

test('투명한 가장자리를 뺀 네모', () => {
  const data = new Uint8Array(6 * 5 * 4);
  for (const [x, y] of [[2, 1], [4, 3]]) data[4 * (y * 6 + x) + 3] = 255;
  data[3] = 5; // 거의 투명한 점은 세지 않는다
  assert.deepEqual(opaqueBox(data, 6, 5), { x: 2, y: 1, w: 3, h: 3 });
  assert.equal(opaqueBox(new Uint8Array(16), 2, 2), null);
});

test('말하는 동안에만 입이 움직인다', () => {
  const say = { at: 1000, ms: 200, mouth: '0900', motion: 'bow', face: 'happy' };
  assert.equal(pose(say, 990).mouth, 0);
  assert.equal(pose(say, 1060).mouth, 1);
  assert.equal(pose(say, 1210).mouth, 0);
  assert.equal(pose(null, 5).talking, false);
  assert.ok(Object.values(pose({ ...say, motion: '모름', face: '모름' }, 1100)).every((v) => typeof v === 'boolean' || Number.isFinite(v)));
});
