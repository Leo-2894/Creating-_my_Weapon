// 3D 캐릭터의 뼈와 표정 이름을 알아본다(LC-102). 화면을 모른다. Mixamo, VRM, Tripo와 흔한 이름을 읽는다.
const HEADS = /^(mixamorig\d*|j_bip_[clr]_|cc_base_|bip\d*|valvebiped|def|org)[:_\-. ]*/;
const PARTS = {
  hips: ['hips', 'hip', 'pelvis'], head: ['head'], neck: ['neck', 'necktwist'],
  arm: ['upperarm', 'uparm', 'arm', 'armupper'], fore: ['forearm', 'lowerarm', 'lowarm', 'armlower'], hand: ['hand', 'wrist', 'palm'],
};
const VRM = { hips: 'hips', neck: 'neck', head: 'head', leftUpperArm: 'armL', leftLowerArm: 'foreL', leftHand: 'handL', rightUpperArm: 'armR', rightLowerArm: 'foreR', rightHand: 'handR' };

// 뼈 이름 하나 → 역할. 모르면 null
export function roleOf(name) {
  const flat = String(name ?? '').replace(/([a-z])([A-Z])/g, '$1_$2').toLowerCase();
  const side = /(^|[^a-z])(l|left)([^a-z]|$)/.test(flat) ? 'L' : /(^|[^a-z])(r|right)([^a-z]|$)/.test(flat) ? 'R' : '';
  const core = flat.replace(HEADS, '').replace(/(^|[^a-z])(l|r|left|right)(?=[^a-z]|$)/g, '').replace(/[^a-z]/g, '');
  const part = Object.keys(PARTS).find((k) => PARTS[k].includes(core));
  if (!part || (['arm', 'fore', 'hand'].includes(part) && !side)) return null;
  return ['arm', 'fore', 'hand'].includes(part) ? part + side : part;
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
const FRONT = [-0.3, -0.6, 0.45];
const HANDS = {
  talk: { R: [0.14, -0.28, 0.62] }, greet: { R: [0.42, 0.45, 0.32] }, show: { R: [0.86, 0, 0.36] }, nod: { R: [-0.24, -0.25, 0.5] }, think: { R: [-0.2, 0.08, 0.56] },
  bow: { R: FRONT, L: FRONT }, sorry: { R: [-0.28, -0.42, 0.55], L: [-0.28, -0.42, 0.55] }, surprised: { R: [0.3, 0.08, 0.52], L: [0.3, 0.08, 0.52] },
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
// 어깨에서 손까지의 자리 t와 두 뼈의 길이로 윗팔과 아랫팔의 방향을 정한다. hint: 팔꿈치가 나갈 쪽
export function reach(t, up, low, hint) {
  const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
  const unit = (a) => { const n = Math.hypot(...a) || 1; return a.map((v) => v / n); };
  const u = unit(t);
  const d = Math.min(Math.max(Math.hypot(...t), Math.abs(up - low) + 0.05 * (up + low)), 0.995 * (up + low));
  const k = dot(hint, u);
  const side = unit(hint.map((v, i) => v - k * u[i]));
  const cos = Math.min(1, Math.max(-1, (up * up + d * d - low * low) / (2 * up * d)));
  const sin = Math.sqrt(1 - cos * cos);
  const upper = u.map((v, i) => v * cos + side[i] * sin);
  return { upper, fore: unit(u.map((v, i) => v * d - upper[i] * up)) };
}
