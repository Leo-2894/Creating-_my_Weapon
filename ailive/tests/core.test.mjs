// 화면을 모르는 동작의 시험. 실행: node --test ailive/tests/core.test.mjs
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { bend, dip, lean, shape, warp } from '../web/core/character.mjs';
import { snap } from '../web/core/face.mjs';
import { createSteps, FOLLOW, plant, share, spin } from '../web/core/gait.mjs';
import { floorOf, opaqueBox } from '../web/core/image.mjs';
import { pickVoice } from '../web/core/player.mjs';
import { around, clear, hands, outline, reach, readFaces, readRig, vrmBones, vrmFaces } from '../web/core/rig.mjs';
import { createScene } from '../web/core/scene.mjs';
import { accents, breath, glide, life, pose, SOLID } from '../web/core/stage.mjs';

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

test('더 있으면 좋은 자세의 그림이 없으면 뜻이 가까운 자세로 대신하고, 그 그림도 없으면 기본 그림을 그 자세처럼 움직인다', () => {
  const at = (name, has) => pose({ ...SAY, moves: { flat: [{ ...FLAT, pose: name, s: 1 }] } }, 1150, has);
  const nine = ['idle', 'talk', 'greet', 'show', 'nod', 'think', 'bow', 'surprised', 'sorry'];
  for (const [name, close] of Object.entries({ open: 'surprised', laugh: 'nod', shy: 'nod', listen: 'think', right: 'talk', cheer: 'surprised' })) {
    assert.equal(at(name, () => true).pose, name);
    assert.deepEqual(at(name, (n) => nine.includes(n)), at(close, (n) => nine.includes(n)));
    assert.deepEqual(at(name), at(close)); // 그림이 한 장뿐인 캐릭터와 3D
  }
  assert.ok(at('cheer').y < 0);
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

test('말을 시작하면 시선과 고개가 먼저 반응하고, 상황마다 다르다', () => {
  const say = (when) => ({ ...SAY, ms: 3000, mouth: '0'.repeat(60), when, moves: { flat: [{ ...FLAT, pose: 'show', s: 3 }] } });
  const at = (when, t, style) => pose(say(when), 1000 + t, () => true, style);
  assert.deepEqual([at('price', 0).hold, at('price', 199).hold, at('price', 200).hold, pose(null, 0).hold], [true, true, false, false]);
  const early = ['greet', 'intro', 'joke', 'unknown', 'praise'].map((w) => { const { x, y, tilt } = at(w, 300); return [x, y, tilt].map((v) => Math.round(v * 100)).join(); });
  assert.equal(new Set(early).size, 5);
  assert.ok(at('price', 300).tilt < -2 && Math.abs(at('price', 1500).tilt) < 1e-9);
  const small = { speed: 1, size: 0.5, rest: 1 }; // 작게 움직이는 캐릭터도 농담에는 보통만큼 움직인다
  assert.equal(at('joke', 300, small).tilt, at('joke', 300).tilt);
  assert.ok(at('price', 300, small).tilt > at('price', 300).tilt / 1.9);
});

test('목표가 갑자기 바뀌어도 조금씩 다가간다', () => {
  const go = glide(80);
  assert.equal(go({ x: 0 }, 16).x, 0);
  let [last, most] = [0, 0];
  for (let i = 0; i < 100; i += 1) { const { x } = go({ x: 1 }, 16); most = Math.max(most, x - last); last = x; }
  assert.ok(most < 0.12 && last > 0.99);
});

const still = Object.fromEntries(SOLID.map((k) => [k, 0]));
const long = { at: 0, ms: 12000, mouth: '0123897310'.repeat(24), face: 'neutral', moves: { flat: [{ pose: 'talk', s: 1, x: 0, y: 0, tilt: 0, size: 1 }], solid: [{ ...still, s: 1, turn: -30, look: -10 }] } };
test('말에 힘이 들어가는 곳에서 몸이 따라간다', () => {
  assert.deepEqual(accents({ mouth: '0'.repeat(40) }), []);
  const say = { ...long, ms: 3000, mouth: `${'2'.repeat(20)}999${'2'.repeat(20)}` };
  assert.deepEqual(accents(say), [1050]);
  assert.ok(pose(say, 1140).beat > 0.9 && pose(say, 300).beat === 0);
});
test('쉴 때도 모션이 끝난 뒤에도 2초 넘게 굳지 않고, 이어질 때 튀지 않는다', () => {
  for (const say of [null, long]) for (const style of [undefined, { speed: 0.6, size: 0.5, rest: 2 }, { speed: 1.5, size: 1.5, rest: 0.5 }]) {
    const go = glide(95, FOLLOW);
    const seen = [];
    for (let t = 0; t < 12000; t += 20) {
      const v = go(share(pose(say, t, undefined, style), { legs: true, face: false, calm: false }), 20);
      seen.push([v.neckX + v.headX, v.chestY + v.neckY + v.headY, v.neckZ + v.headZ, 2 * v.weight]);
    }
    for (let i = 100; i < seen.length; i += 1) {
      assert.ok(seen[0].some((_, k) => { const part = seen.slice(i - 100, i).map((x) => x[k]); return Math.max(...part) - Math.min(...part) > 0.8; }), `${i * 20}ms`);
      for (const k of [0, 1, 2, 3]) assert.ok(Math.abs(seen[i][k] - seen[i - 1][k]) < 3, `${i * 20}ms ${k}`);
    }
  }
  assert.deepEqual(life(5000), life(5000)); // 모든 화면이 같다
  assert.ok(Object.values(life(0)).every(Number.isFinite));
});
test('허리, 가슴, 목, 머리가 이어서 따라온다', () => {
  const go = glide(95, FOLLOW);
  const at = { ...pose(null, 0), life: { weight: 0, look: 0, tip: 0, nod: 0 } };
  const goal = (n) => share({ ...at, solid: { ...still, bend: n, nod: n } }, { legs: true, face: true, calm: false });
  go(goal(0), 16);
  const half = {};
  for (let t = 16; t < 2000; t += 16) for (const [k, v] of Object.entries(go(goal(10), 16))) if (v > goal(10)[k] / 2) half[k] ??= t;
  assert.ok(half.waistX < half.chestX && half.chestX < half.neckX && half.neckX < half.headX, JSON.stringify(half));
});
test('돌 때 디딘 발은 미끄러지지 않고 한 발씩 옮긴다', () => {
  const steps = createSteps();
  // 키 1인 다리. 무릎이 조금 앞으로 나와 있다
  const leg = (x) => ({ foot: [x, 0.05, 0], up: 0.23, low: 0.23, off: [0, 0, 0.02], d: 0.45 });
  const legs = { L: leg(0.05), R: leg(-0.05) };
  let [last, moved, most] = [null, 0, 0];
  for (let t = 0; t < 6000; t += 16) {
    const { feet, yaw, on } = steps(t < 3000 ? -30 : 20, 16);
    assert.ok(!(feet.L.lift && feet.R.lift)); // 한 발은 늘 바닥에 있다
    const joints = { L: spin([0.05 + 0.02 * on, 0.5, 0], yaw), R: spin([-0.05 + 0.02 * on, 0.5, 0], yaw) };
    const go = plant(legs, joints, feet);
    for (const s of ['L', 'R']) {
      const end = joints[s].map((v, i) => v + (i === 1 ? go.drop : 0) + 0.23 * go[s].upper[i] + 0.23 * go[s].fore[i]);
      const want = spin(legs[s].foot, feet[s].yaw);
      assert.ok(Math.hypot(end[0] - want[0], end[2] - want[2]) < 0.002, `${t} ${s}`);
      if (last && !feet[s].lift && !last[s].lift) assert.ok(Math.abs(feet[s].yaw - last[s].yaw) < 0.5);
      if (feet[s].lift) moved += 1;
    }
    most = Math.max(most, -go.drop);
    last = feet;
  }
  assert.ok(moved > 50 && Math.abs(last.L.yaw - 20) < 1 && Math.abs(last.R.yaw - 20) < 1);
  assert.ok(most < 0.03);
});
test('다리 뼈가 골반에 이어져 있을 때만 다리로 움직인다', () => {
  const nodes = body(['Hips', 'Spine', 'Chest', 'Neck', 'Head'], both('#_Shoulder', '#_Upperarm', '#_Forearm', '#_Hand'));
  const add = (names, from) => names.reduce((parent, name) => nodes.push({ name, parent, bone: true }) - 1, from);
  add(['L_Thigh', 'L_Calf', 'L_Foot'], 1);
  assert.equal(readRig(nodes).roles.footL, undefined);
  add(['R_Thigh', 'R_Calf', 'R_Foot'], 1);
  const { roles } = readRig(nodes);
  assert.deepEqual(['thighL', 'calfL', 'footL', 'thighR', 'calfR', 'footR'].map((k) => nodes[roles[k]].name), ['L_Thigh', 'L_Calf', 'L_Foot', 'R_Thigh', 'R_Calf', 'R_Foot']);
});
test('2D 그림은 발을 두고 휘며, 바뀌는 동안 입의 자리가 같다', () => {
  assert.ok(dip(-1) === 0 && dip(130) === 1 && Math.abs(dip(1200)) < 0.01);
  for (let u = 1; u < 1000; u += 1) assert.ok(Math.abs(dip(u) - dip(u - 1)) < 0.03);
  const same = warp({ x: 0.5, y: 0.2 }, { x: 0.5, y: 0.2 }, 0.8);
  assert.ok(same.tall === 1 && [0, 0.3, 0.8].every((h) => same.push(h) === 0));
  const { tall, push } = warp({ x: 0.5, y: 0.2 }, { x: 0.45, y: 0.3 }, 0.8);
  assert.ok(Math.abs(0.98 - (0.98 - 0.2) * tall - 0.3) < 1e-9); // 높이
  assert.ok(Math.abs(0.5 + push(0.98 - 0.2) / 0.8 - 0.45) < 1e-9); // 옆
  assert.ok(push(0) === 0 && Math.abs(push(0.4)) < Math.abs(push(0.78)) / 6); // 발은 두고 다리는 거의 그대로다
  const far = warp({ x: 0.48, y: 0.23 }, { x: 0.52, y: 0.16 }, 0.8); // 입의 자리가 가장 다른 두 그림
  assert.ok((Math.atan(far.push(0.45) / 0.45) * 180) / Math.PI < 0.8);
  assert.ok(!/translateX|rotate|skew/.test(shape({ y: 0.03, squash: 0, size: 1, nod: 0, beat: 1 })));
});
// 화면과 같은 차례로 1초에 60번 그려 본다. 발에서 골반과 머리까지의 선이 수직에서 벗어난 각도(도)
const MOVES = JSON.parse(readFileSync(new URL('../motions.json', import.meta.url), 'utf8'));
const [MOUTH, WIDE] = [0.82, 0.8];
function lines(move, style, from = 0) {
  const total = 1000 * move.flat.reduce((n, x) => n + x.s, 0);
  const say = { ...long, at: from + 400, ms: total + 3000, mouth: '0123897310'.repeat(30), when: move.when, moves: move };
  const go = glide(85, { hip: 100, chest: 125, head: 155 });
  const out = [];
  for (let t = from; t < from + total + 4800; t += 1000 / 60) {
    const p = pose(say, t, () => true, style);
    const v = go({ ...lean(p, WIDE), squash: p.squash, y: p.y, beat: p.beat, nod: p.life.nod }, 1000 / 60, p.speed);
    const low = v.squash + Math.max(0, v.y) + 0.008 * v.beat + 0.003 * v.nod + 0.006 * breath(t); // shape()와 같다
    const line = (h) => (Math.atan((bend(h, v, MOUTH) * (1 + low / 2)) / (h * (1 - low))) * 180) / Math.PI;
    out.push({ hip: line(0.58 * MOUTH), head: line(MOUTH), top: line(1.15 * MOUTH), at: [bend(0.58 * MOUTH, v, MOUTH), bend(MOUTH, v, MOUTH), MOUTH * low - Math.min(0, v.y)], chest: v.chest });
  }
  return out;
}
test('모션 82개의 모든 때에 다리는 거의 서 있고 머리는 발 위에 남는다', () => {
  assert.equal(MOVES.length, 82);
  const [card, big] = [{ speed: 1.1, size: 0.7, rest: 1.4 }, { speed: 1.5, size: 1.5, rest: 0.5 }];
  let most = 0;
  for (const move of MOVES) for (const style of [undefined, card, big]) for (const from of [0, 4700]) {
    const seen = lines(move, style, from);
    const far = (k) => Math.max(...seen.map((x) => Math.abs(x[k])));
    assert.ok(far('hip') <= 2, `${move.id} 골반 ${far('hip')}`);
    assert.ok(far('head') <= 5 && far('top') <= 5, `${move.id} 머리 ${far('head')} ${far('top')}`);
    most = Math.max(most, far('chest'));
    for (let i = 1; i < seen.length; i += 1) assert.ok(Math.abs(seen[i].head - seen[i - 1].head) < 0.4, `${move.id} 갑자기 기운다`);
    // 어느 2초에도 골반이나 머리가 키의 0.6% 넘게 움직인다
    for (let i = 120; i < seen.length; i += 20) {
      const [hip, side, up] = [0, 1, 2].map((k) => { const part = seen.slice(i - 120, i).map((x) => x.at[k]); return Math.max(...part) - Math.min(...part); });
      assert.ok(Math.max(hip, Math.hypot(side, up)) > 0.006, `${move.id} ${style?.size} ${i} 굳는다`);
    }
  }
  assert.ok(most > 4); // 허리 위는 눈에 띄게 기운다
});
test('몸은 골반, 가슴, 머리 순서로 휘고 꺾이는 곳이 없다', () => {
  const v = lean({ tilt: 7, x: 0, beat: 0, solid: { tip: 0 }, life: { weight: 0, look: 0, tip: 0 } }, WIDE);
  assert.ok(v.hip < 0 && v.chest > 4 && Math.abs(v.head) < v.chest / 3); // 골반은 반대쪽으로 빠지고 머리는 거의 바로 선다
  const step = (h) => bend(h + 0.004, v, MOUTH) - bend(h, v, MOUTH);
  for (let h = 0.004; h < 1; h += 0.004) assert.ok(Math.abs(step(h) - step(h - 0.004)) < 0.0001, `${h}`);
  const at = (goal) => { const go = glide(85, { hip: 100, chest: 125, head: 155 }); go({ hip: 0, chest: 0, head: 0 }, 16); let out; for (let i = 0; i < 12; i += 1) out = go(goal, 16); return out; };
  const late = at({ hip: 1, chest: 1, head: 1 });
  assert.ok(late.hip > late.chest && late.chest > late.head);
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

// 살색 바탕에 눈 둘, 짧은 코 그늘, 입 선을 그린 얼굴 사진. tilt: 입 선이 오른쪽으로 내려가는 정도
function drawFace({ eyes = true, lips = true, tilt = 0 } = {}) {
  const image = { width: 256, height: 256, data: new Uint8ClampedArray(256 * 256 * 4) };
  for (let y = 0; y < 256; y += 1) for (let x = 0; x < 256; x += 1) {
    const [u, v] = [x / 256, y / 256];
    let c = [250, 215, 190];
    if (v < 0.2) c = [60, 50, 50]; // 앞머리
    if (eyes && [0.32, 0.68].some((e) => ((u - e) / 0.07) ** 2 + ((v - 0.4) / 0.045) ** 2 < 1)) c = [50, 40, 60];
    if (Math.abs(u - 0.5) < 0.02 && Math.abs(v - 0.55) < 0.006) c = [190, 140, 120];
    if (lips && Math.abs(u - 0.5) < 0.08 && Math.abs(v - 0.65 - tilt * (u - 0.5)) < 0.006) c = [170, 100, 95];
    image.data.set([...c, 255], (y * 256 + x) * 4);
  }
  return image;
}
const TRUE = { mouth: { x: 0.5, y: 0.65, width: 0.16, height: 0.02 }, left: { x: 0.32, y: 0.4, width: 0.14, height: 0.09 }, right: { x: 0.68, y: 0.4, width: 0.14, height: 0.09 } };
const moved = (dx, dy) => Object.fromEntries(Object.entries(TRUE).map(([k, f]) => [k, { ...f, x: f.x + dx, y: f.y + dy }]));
const off = (a, k) => Math.hypot(a[k].x - TRUE[k].x, a[k].y - TRUE[k].y);

test('알려 준 눈과 입의 자리가 함께 밀려 있어도 그려진 자리로 되돌린다', () => {
  for (const [dx, dy] of [[0, 0], [0.09, 0], [-0.09, 0.02], [0.05, -0.05]]) {
    const got = snap(drawFace(), moved(dx, dy));
    for (const k of ['mouth', 'left', 'right']) assert.ok(off(got, k) < 0.015, `${dx},${dy} ${k} ${off(got, k)}`);
  }
});

test('입 선이 없으면 눈이 밀린 만큼 옮기고, 눈도 없으면 받은 자리를 그대로 쓴다', () => {
  assert.ok(off(snap(drawFace({ lips: false }), moved(0.09, 0)), 'mouth') < 0.02); // 코의 그늘에 끌리지 않는다
  assert.deepEqual(snap(drawFace({ eyes: false, lips: false }), moved(0.09, 0)), moved(0.09, 0));
});

test('입의 기울기를 입 선에서 잰다', () => {
  assert.ok(snap(drawFace({ tilt: 0.2 }), TRUE).mouth.roll > 0.05);
  assert.ok(Math.abs(snap(drawFace(), TRUE).mouth.roll) < 0.02);
});
