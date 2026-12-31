// 3D 캐릭터의 뼈와 표정 이름을 알아본다(LC-102). 화면을 모른다. Mixamo, VRM, Tripo와 흔한 이름을 읽는다.
const HEADS = /^(mixamorig\d*|j_bip_[clr]_|cc_base_|bip\d*|valvebiped|def|org)[:_\-. ]*/;
const PARTS = {
  hips: ['hips', 'hip', 'pelvis'], head: ['head'], neck: ['neck', 'necktwist'],
  thigh: ['thigh', 'upperleg', 'upleg', 'legupper'], calf: ['calf', 'lowerleg', 'leg', 'shin', 'leglower'], foot: ['foot', 'ankle'],
  arm: ['upperarm', 'uparm', 'arm', 'armupper'], fore: ['forearm', 'lowerarm', 'lowarm', 'armlower'], hand: ['hand', 'wrist', 'palm'],
};
const VRM = { hips: 'hips', neck: 'neck', head: 'head', leftUpperArm: 'armL', leftLowerArm: 'foreL', leftHand: 'handL', rightUpperArm: 'armR', rightLowerArm: 'foreR', rightHand: 'handR',
  leftUpperLeg: 'thighL', leftLowerLeg: 'calfL', leftFoot: 'footL', rightUpperLeg: 'thighR', rightLowerLeg: 'calfR', rightFoot: 'footR' };
const PAIRED = ['arm', 'fore', 'hand', 'thigh', 'calf', 'foot'];

// 뼈 이름 하나 → 역할. 모르면 null
export function roleOf(name) {
  const flat = String(name ?? '').replace(/([a-z])([A-Z])/g, '$1_$2').toLowerCase();
  const side = /(^|[^a-z])(l|left)([^a-z]|$)/.test(flat) ? 'L' : /(^|[^a-z])(r|right)([^a-z]|$)/.test(flat) ? 'R' : '';
  const core = flat.replace(HEADS, '').replace(/(^|[^a-z])(l|r|left|right)(?=[^a-z]|$)/g, '').replace(/[^a-z]/g, '');
  const part = Object.keys(PARTS).find((k) => PARTS[k].includes(core));
  if (!part || (PAIRED.includes(part) && !side)) return null;
  return PAIRED.includes(part) ? part + side : part;
}

// nodes: [{ name, parent(번호 또는 -1), bone }]. human: VRM이 적어 둔 { 뼈: 번호 }
// { roles: { 역할: 번호 }, why }. 움직일 수 없으면 roles는 null이고 why에 까닭이 있다.
export function readRig(nodes, human = null) {
  const bones = nodes.filter((n) => n.bone);
  if (!bones.length) return { roles: null, why: '뼈대가 없는 파일입니다.' };
  const roles = {};
  for (const [k, i] of Object.entries(human ?? {})) if (VRM[k] && nodes[i]) roles[VRM[k]] = i;
  const up = (i) => { const out = []; for (let p = nodes[i].parent; p >= 0; p = nodes[p].parent) out.push(p); return out; };
  nodes.forEach((n, i) => {
    const role = n.bone && roleOf(n.name);
    if (role && role !== 'hips' && role !== 'neck') roles[role] ??= i;
  });
  if (roles.head !== undefined) roles.hips ??= up(roles.head).findLast((i) => nodes[i].bone && roleOf(nodes[i].name) === 'hips');
  const chain = roles.head === undefined ? [] : up(roles.head).reverse(); // 아래에서 위로
  const at = chain.indexOf(roles.hips);
  const spine = at < 0 ? [] : chain.slice(at + 1);
  if (!spine.length) return { roles: null, why: `뼈 이름을 알아보지 못했습니다(${bones.slice(0, 4).map((n) => n.name).join(', ')} …).` };
  roles.neck = spine.find((i) => roleOf(nodes[i].name) === 'neck') ?? (spine.includes(roles.neck) ? roles.neck : undefined);
  if (roles.neck === undefined) delete roles.neck;
  const back = roles.neck === undefined ? spine : spine.slice(0, spine.indexOf(roles.neck));
  if (back.length) { roles.waist = back[0]; roles.chest = back.at(-1); }
  for (const s of ['L', 'R']) if (!['arm', 'fore', 'hand'].every((k) => roles[k + s] !== undefined)) for (const k of ['fore', 'hand']) delete roles[k + s];
  // 두 다리가 골반에서 허벅지, 종아리, 발로 이어지지 않으면 다리는 움직이지 않는다
  const under = (a, b) => a !== undefined && b !== undefined && up(a).includes(b);
  if (!['L', 'R'].every((s) => under(roles[`foot${s}`], roles[`calf${s}`]) && under(roles[`calf${s}`], roles[`thigh${s}`]) && under(roles[`thigh${s}`], roles.hips))) for (const s of ['L', 'R']) for (const k of ['thigh', 'calf', 'foot']) delete roles[k + s];
  return { roles, why: '' };
}

const FACES = {
  open: /^(fcl_mth_a|mouth_?open|jaw_?open|viseme_aa|v_aa|aa|a|あ)$/,
  blink: /^(fcl_eye_close|blink|eyes?_?closed?|(eye_?)?blink_?(left|right|l|r)|まばたき)$/,
  happy: /^(fcl_all_joy|happy|joy|smile|mouth_?smile_?(left|right|l|r)?)$/,
  relaxed: /^(fcl_all_fun|relaxed|fun)$/,
  sad: /^(fcl_all_sorrow|sad|sorrow|mouth_?frown_?(left|right|l|r)?)$/,
  surprised: /^(fcl_all_surprised|surprised?)$/,
};
const PRESET = { aa: 'open', a: 'open', blink: 'blink', happy: 'happy', joy: 'happy', relaxed: 'relaxed', fun: 'relaxed', sad: 'sad', sorrow: 'sad', surprised: 'surprised' };

// 그물 하나의 표정 이름들 → { 표정: { 번호: 세기 } }. 아는 것이 없으면 null
export function readFaces(names, given = {}) {
  const out = structuredClone(given);
  names.forEach((name, i) => {
    const flat = String(name).split('.').at(-1).replace(/([a-z])([A-Z])/g, '$1_$2').toLowerCase();
    for (const [k, like] of Object.entries(FACES)) if (!given[k] && like.test(flat)) (out[k] ??= {})[i] = 1;
  });
  return Object.keys(out).length ? out : null;
}

// VRM 0과 1의 표정 목록 → { 그물 번호: { 표정: { 번호: 세기 } } }
export function vrmFaces(doc) {
  const out = {};
  const add = (mesh, face, index, weight) => { if (mesh !== undefined && face) ((out[mesh] ??= {})[face] ??= {})[index] = Math.min(1, weight); };
  for (const [name, x] of Object.entries(doc.extensions?.VRMC_vrm?.expressions?.preset ?? {})) for (const b of x.morphTargetBinds ?? []) add(doc.nodes[b.node]?.mesh, PRESET[name], b.index, b.weight);
  for (const g of doc.extensions?.VRM?.blendShapeMaster?.blendShapeGroups ?? []) for (const b of g.binds ?? []) add(b.mesh, PRESET[g.presetName?.toLowerCase()], b.index, b.weight / 100);
  return out;
}
export function vrmBones(doc) {
  const one = doc.extensions?.VRMC_vrm?.humanoid?.humanBones;
  if (one) return Object.fromEntries(Object.entries(one).map(([k, v]) => [k, v.node]));
  const old = doc.extensions?.VRM?.humanoid?.humanBones;
  return old ? Object.fromEntries(old.map((b) => [b.bone, b.node])) : null;
}

// ---- 팔 ----
// 손이 갈 자리: 어깨에서 [바깥, 위, 앞]으로, 팔 길이의 비율. 상품은 화면 왼쪽(캐릭터의 오른손 쪽)에 있다.
const DOWN = [0.22, -0.94, 0.08];
const FRONT = [-0.08, -0.6, 0.45]; // 손목의 자리다. 손끝이 가운데에서 만나고 팔은 엇갈리지 않는다
const HANDS = {
  talk: { R: [0.14, -0.28, 0.62] }, greet: { R: [0.42, 0.45, 0.32] }, show: { R: [0.86, 0, 0.36] }, nod: { R: [-0.08, -0.25, 0.5] }, think: { R: [-0.02, 0.05, 0.5] },
  bow: { R: FRONT, L: FRONT }, sorry: { R: [-0.06, -0.42, 0.52], L: [-0.06, -0.42, 0.52] }, surprised: { R: [0.3, 0.08, 0.52], L: [0.3, 0.08, 0.52] },
};
export function hands(pose, now) {
  const out = {};
  for (const s of ['L', 'R']) {
    const [x, y, z] = HANDS[pose]?.[s] ?? DOWN;
    const wave = pose === 'greet' && s === 'R' ? 0.13 * Math.sin((2 * Math.PI * now) / 620) : 0;
    Object.assign(out, { [`${s}x`]: x + wave, [`${s}y`]: y, [`${s}z`]: z });
  }
  return out;
}
// 몸(팔을 뺀 점들)의 폭과 두께를 높이마다 적어 둔다. points: [x, y, z]의 나열, 키는 1, 앞은 +z
const CELL = 0.03;
export function outline(points) {
  const [half, front] = [new Map(), new Map()];
  const cell = (v) => Math.round(v / CELL);
  const most = (map, key, v) => { if (!(map.get(key) >= v)) map.set(key, v); };
  for (let i = 0; i < points.length; i += 3) {
    const [x, y, z] = [points[i], cell(points[i + 1]), points[i + 2]];
    most(half, `${y},${Math.sign(x) || 1}`, Math.abs(x));
    most(front, `${y},${cell(x)}`, z);
  }
  const around = (map, y, x, wide) => { // 곁의 칸까지 본다
    let v = -Infinity;
    for (const i of [-1, 0, 1]) for (const j of wide) v = Math.max(v, map.get(`${cell(y) + i},${x + j}`) ?? -Infinity);
    return v;
  };
  return { half: (side, y) => around(half, y, side, [0]), front: (x, y) => around(front, y, cell(x), [-1, 0, 1]) };
}
// 손이 몸을 뚫지 않는 자리. h: 손의 자리, r: 손의 크기, lean: 숙여서 몸이 손 쪽으로 나온 만큼. ahead: 앞으로 비키는 몫(0~1). 내린 손은 옆으로, 앞에 둔 손은 앞으로 비킨다
export function clear([x, y, z], body, side, r, lean = 0, ahead = 1) {
  const wide = body.half(side, y) + r;
  if (!(x * side < wide)) return [x, y, z];
  return [x + (side * wide - x) * (1 - ahead), y, z + Math.max(0, body.front(x, y) + r + lean - z) * ahead];
}
const ELBOWS = [[0.5, -0.6, -0.5], [0.8, -0.6, -0.2], [1, -0.4, 0], [1, -0.1, 0.3]]; // 팔꿈치가 나갈 쪽 [바깥, 위, 앞]
// 아랫팔이 몸을 가장 덜 지나는 팔. from: 어깨, h: 손의 자리, side: 바깥(1 또는 -1). 손을 조금 더 앞으로 내미는 것까지 본다
export function around({ from, h, up, low, side, r }, body, lean = 0) {
  let best = null;
  for (const more of [0, 0.1, 0.2, 0.3]) {
    const t = h.map((v, i) => v - from[i] + (i === 2 ? more * (up + low) : 0));
    for (const elbow of ELBOWS) {
      const go = reach(t, up, low, [elbow[0] * side, elbow[1], elbow[2]]);
      let deep = 0;
      for (const k of [0, 0.25, 0.5, 0.75, 1, 1.3]) {
        const [x, y, z] = from.map((v, i) => v + go.upper[i] * up + go.fore[i] * low * k);
        const under = lean && y < lean.y ? lean.k * (lean.y - y) : 0;
        deep += Math.max(0, Math.min(body.half(side, y) + r - x * side, body.front(x, y) + r + under - z));
      }
      deep += 0.02 * more; // 비슷하면 덜 내민다
      if (!best || deep < best.deep - 0.003) best = { deep, t, elbow };
    }
  }
  return best;
}
// 어깨에서 손까지의 자리 t와 두 뼈의 길이로 윗팔과 아랫팔의 방향을 정한다. hint: 팔꿈치가 나갈 쪽
export function reach(t, up, low, hint, most = 0.995) {
  const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
  const unit = (a) => { const n = Math.hypot(...a) || 1; return a.map((v) => v / n); };
  const u = unit(t);
  const d = Math.min(Math.max(Math.hypot(...t), Math.abs(up - low) + 0.05 * (up + low)), most * (up + low));
  const k = dot(hint, u);
  const side = unit(hint.map((v, i) => v - k * u[i]));
  const cos = Math.min(1, Math.max(-1, (up * up + d * d - low * low) / (2 * up * d)));
  const sin = Math.sqrt(1 - cos * cos);
  const upper = u.map((v, i) => v * cos + side[i] * sin);
  return { upper, fore: unit(u.map((v, i) => v * d - upper[i] * up)) };
}
