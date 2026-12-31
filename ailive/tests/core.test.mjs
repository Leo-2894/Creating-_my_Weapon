// 화면을 모르는 동작의 시험. 실행: node --test ailive/tests/core.test.mjs
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { floorOf, opaqueBox } from '../web/core/image.mjs';
import { pickVoice } from '../web/core/player.mjs';
import { around, clear, hands, outline, reach, readFaces, readRig, vrmBones, vrmFaces } from '../web/core/rig.mjs';
import { createScene } from '../web/core/scene.mjs';
import { glide, pose } from '../web/core/stage.mjs';

test('투명한 가장자리를 뺀 네모', () => {
  const data = new Uint8Array(6 * 5 * 4);
  for (const [x, y] of [[2, 1], [4, 3]]) data[4 * (y * 6 + x) + 3] = 255;
  data[3] = 5; // 거의 투명한 점은 세지 않는다
  assert.deepEqual(opaqueBox(data, 6, 5), { x: 2, y: 1, w: 3, h: 3 });
  assert.equal(opaqueBox(new Uint8Array(16), 2, 2), null);
});

test('앞에 작은 물건이 있어도 상품이 바닥에 닿은 높이를 찾는다', () => {
  const picture = (ends) => { // ends: 세로줄마다 상품이 끝나는 높이
    const data = new Uint8Array(ends.length * 10 * 4);
    ends.forEach((end, x) => { for (let y = 0; y < end; y += 1) data[4 * (y * ends.length + x) + 3] = 255; });
    return floorOf(data, ends.length, 10);
  };
  assert.equal(picture([10, 10, 10, 10, 10]), 0);
  assert.ok(Math.abs(picture([8, 8, 8, 8, 8, 8, 8, 10, 10, 0]) - 0.2) < 1e-9); // 통은 8, 숟가락은 10
  assert.equal(picture([0, 0]), 0);
});

test('배경은 다 읽은 뒤에 바꾸고, 늦게 읽힌 앞의 그림이 나중에 고른 배경을 덮지 않는다', async () => {
  const [seen, wait] = [[], {}];
  const paint = createScene((url, clear) => seen.push([url, clear]), (url) => new Promise((ok, no) => { wait[url] = { ok, no }; }));
  const slow = paint('/a');
  const quick = paint('/b');
  assert.deepEqual(seen, []);
  wait['/b'].ok();
  await quick;
  wait['/a'].ok();
  await slow;
  await paint('clear');
  const broken = paint('/c');
  wait['/c'].no();
  await broken;
  assert.deepEqual(seen, [['/b', false], [null, true], [null, false]]);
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

test('브라우저가 대신 읽을 때 같은 성별의 한국어 목소리를 고른다', () => {
  const v = (name, lang = 'ko-KR') => ({ name, lang });
  const [heami, injoon, other] = [v('Microsoft Heami - Korean'), v('Microsoft InJoon Online (Natural)'), v('Alex Male', 'en-US')];
  assert.deepEqual(pickVoice([other, heami, injoon], 'M'), { voice: injoon, pitch: 1 });
  assert.deepEqual(pickVoice([injoon, heami], 'F'), { voice: heami, pitch: 1 });
  assert.deepEqual(pickVoice([other, heami], 'M'), { voice: heami, pitch: 0.6 }); // 남성 목소리가 없으면 낮춘다
  assert.deepEqual(pickVoice([other], 'M'), { voice: null, pitch: 1 });
});

// 이름들을 한 줄로 이어진 몸통과 두 팔로 엮는다
function body(spine, arm) {
  const nodes = [{ name: 'Armature', parent: -1, bone: false }];
  const chain = (names, from) => names.reduce((parent, name) => nodes.push({ name, parent, bone: true }) - 1, from);
  chain(spine, 0);
  for (const s of [0, 1]) chain(arm.map((n) => n[s]), Math.max(1, spine.length - 2));
  return nodes;
}
const both = (...names) => names.map((n) => [n.replace('*', 'Left').replace('#', 'L').replace('~', 'l'), n.replace('*', 'Right').replace('#', 'R').replace('~', 'r')]);
test('Mixamo, VRM, Tripo와 흔한 뼈 이름을 알아본다', () => {
  const named = (nodes) => { const { roles, why } = readRig(nodes); assert.equal(why, ''); return Object.fromEntries(Object.entries(roles).map(([k, i]) => [k, nodes[i].name])); };
  for (const [spine, arm] of [
    [['mixamorig:Hips', 'mixamorig:Spine', 'mixamorig:Spine1', 'mixamorig:Neck', 'mixamorig:Head'], both('mixamorig:*Shoulder', 'mixamorig:*Arm', 'mixamorig:*ForeArm', 'mixamorig:*Hand')],
    [['J_Bip_C_Hips', 'J_Bip_C_Spine', 'J_Bip_C_Chest', 'J_Bip_C_Neck', 'J_Bip_C_Head'], both('J_Bip_#_Shoulder', 'J_Bip_#_UpperArm', 'J_Bip_#_LowerArm', 'J_Bip_#_Hand')],
    [['Hip', 'Waist', 'Spine02', 'NeckTwist01', 'Head'], both('#_Clavicle', '#_Upperarm', '#_Forearm', '#_Hand')],
    [['hips', 'spine', 'chest', 'neck', 'head'], both('shoulder.~', 'upperarm.~', 'lowerarm.~', 'hand.~')],
  ]) {
    const got = named(body(spine, arm));
    assert.deepEqual([got.hips, got.waist, got.chest, got.neck, got.head], spine);
    for (const [s, i] of [['L', 0], ['R', 1]]) assert.deepEqual([got[`arm${s}`], got[`fore${s}`], got[`hand${s}`]], arm.slice(1).map((n) => n[i]));
  }
});
test('뼈대가 없거나 알아보지 못하면 까닭을 알린다', () => {
  assert.match(readRig([{ name: 'Avocado', parent: -1, bone: false }]).why, /뼈대가 없는/);
  const odd = readRig(body(['joint_1', 'joint_2', 'joint_3'], both('a#', 'b#')));
  assert.equal(odd.roles, null);
  assert.match(odd.why, /joint_1/);
  // VRM은 이름이 낯설어도 따로 적어 둔 것을 쓴다
  const vrm = { extensions: { VRM: { humanoid: { humanBones: [['hips', 1], ['neck', 3], ['head', 4]].map(([bone, node]) => ({ bone, node })) } } } };
  assert.deepEqual(readRig(body(['가', '나', '다', '라'], []), vrmBones(vrm)).roles, { hips: 1, neck: 3, head: 4, waist: 2, chest: 2 });
});
test('표정 이름을 읽고, VRM이 적어 둔 표정을 먼저 쓴다', () => {
  assert.deepEqual(readFaces(['Face.Fcl_MTH_A', 'Fcl_EYE_Close', 'Fcl_ALL_Joy', 'Fcl_ALL_Angry']), { open: { 0: 1 }, blink: { 1: 1 }, happy: { 2: 1 } });
  assert.deepEqual(readFaces(['eyeBlinkLeft', 'eyeBlinkRight', 'jawOpen']), { blink: { 0: 1, 1: 1 }, open: { 2: 1 } });
  assert.equal(readFaces(['Key 1']), null);
  const doc = { nodes: [{}, { mesh: 2 }], extensions: { VRMC_vrm: { expressions: { preset: { aa: { morphTargetBinds: [{ node: 1, index: 7, weight: 0.8 }] } } } } } };
  assert.deepEqual(readFaces(['a'], vrmFaces(doc)[2]), { open: { 7: 0.8 } });
});
test('손이 정한 자리에 닿고 팔 길이는 그대로다', () => {
  for (const pose of ['idle', 'talk', 'greet', 'show', 'bow', 'surprised']) {
    const h = hands(pose, 400);
    const to = [-h.Rx, h.Ry, h.Rz].map((v) => v * 1.1);
    const { upper, fore } = reach(to, 0.6, 0.5, [-0.5, -0.6, -0.5]);
    const end = upper.map((v, i) => v * 0.6 + fore[i] * 0.5);
    assert.ok(Math.hypot(...end.map((v, i) => v - to[i])) < 0.02, `${pose} ${end}`);
    for (const d of [upper, fore]) assert.ok(Math.abs(Math.hypot(...d) - 1) < 1e-9);
  }
});

test('손과 아랫팔이 몸을 뚫지 않는 자리로 비킨다', () => {
  const points = []; // 폭 0.4, 두께 0.3인 몸통
  for (let x = -0.2; x <= 0.201; x += 0.02) for (let y = 0; y <= 0.8; y += 0.02) points.push(x, y, 0.15, x, y, -0.15);
  const body = outline(points);
  const inside = ([x, y, z]) => Math.abs(x) < 0.2 && y < 0.8 && Math.abs(z) < 0.15;
  assert.ok(Math.abs(body.half(1, 0.4) - 0.2) < 0.02 && Math.abs(body.front(0, 0.4) - 0.15) < 1e-9);
  assert.ok(clear([0.1, 0.4, 0.05], body, 1, 0.03, 0, 0)[0] > 0.2); // 내린 손은 옆으로
  assert.ok(clear([-0.1, 0.4, 0.05], body, -1, 0.03, 0, 0)[0] < -0.2);
  assert.ok(clear([0.1, 0.4, 0.05], body, 1, 0.03, 0.05, 1)[2] > 0.229); // 앞에 둔 손은 앞으로
  assert.deepEqual(clear([0.5, 0.4, 0], body, 1, 0.03), [0.5, 0.4, 0]); // 멀면 그대로
  const from = [0.22, 0.75, 0];
  const way = around({ from, h: [0.03, 0.45, 0.2], up: 0.25, low: 0.25, side: 1, r: 0.03 }, body);
  const go = reach(way.t, 0.25, 0.25, way.elbow);
  for (const k of [0, 0.25, 0.5, 0.75, 1]) assert.ok(!inside(from.map((v, i) => v + 0.25 * go.upper[i] + 0.25 * k * go.fore[i])), String(k));
});
