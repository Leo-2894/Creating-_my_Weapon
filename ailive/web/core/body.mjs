// 3D 진행자(LC-100, LC-102). 2D와 같은 값(pose)을 받아 뼈를 돌린다. 입과 눈꺼풀은 파일에 든 표정을 쓰고, 없으면 얼굴에 그림을 붙인다.
import * as THREE from 'three';
import { DecalGeometry } from 'three/addons/geometries/DecalGeometry.js';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { MeshoptDecoder } from 'meshoptimizer/decoder';
import { snap } from './face.mjs';
import { createSteps, FOLLOW, plant, share } from './gait.mjs';
import { around, clear, hands, outline, reach, readFaces, readRig } from './rig.mjs';
import { breath, glide, pose, STILL } from './stage.mjs';

const RAD = Math.PI / 180;
const HEAD = 0.1856; // 처음 만든 캐릭터의 머리뼈부터 정수리까지의 길이(키의 비율). 얼굴 크기의 기준이다
const SLOW_FPS = 20;
const EYES = true; // 눈 깜빡임
const calm = globalThis.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
const at = (o) => o.getWorldPosition(new THREE.Vector3());

export async function createBody(box, url, face, { onSlow = () => {} } = {}) {
  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true }); // WebGL이 없으면 던진다. 부른 쪽이 2D로 바꾼다
  const watchSize = new ResizeObserver(() => resize());
  let live = true;
  let spread = 0.62; // 화면에 들어와야 하는 폭. 팔을 펴는 캐릭터는 더 넓다
  function dispose() {
    live = false;
    watchSize.disconnect();
    renderer.dispose();
    renderer.forceContextLoss();
    renderer.domElement.remove();
  }
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(20, 1, 0.1, 20);
  function resize() {
    const { clientWidth: w, clientHeight: h } = box;
    if (!w || !h) return;
    renderer.setPixelRatio(Math.min(2, devicePixelRatio));
    renderer.setSize(w, h);
    camera.aspect = w / h;
    // 키 1과 팔을 뻗은 폭이 모두 들어오게 물러난다
    camera.position.set(0, 0.5, Math.max(1.08, spread / camera.aspect) / (2 * Math.tan((camera.fov * RAD) / 2)));
    camera.updateProjectionMatrix();
  }
  try {
    const { scene: model } = await new GLTFLoader().setMeshoptDecoder(MeshoptDecoder).loadAsync(url);
    if (!live) throw new Error('닫힌 화면');
    model.updateMatrixWorld(true);
    const [nodes, meshes] = [[], []];
    model.traverse((o) => { nodes.push(o); if (o.isMesh) meshes.push(o); });
    if (!meshes.length) throw new Error('모양이 들어 있지 않은 파일입니다.');
    const human = Object.fromEntries(nodes.flatMap((o, i) => (o.userData.human ? [[o.userData.human, i]] : [])));
    const { roles, why } = readRig(nodes.map((o) => ({ name: o.userData.name ?? o.name, parent: nodes.indexOf(o.parent), bone: o.isBone })), human);
    const bones = Object.fromEntries(Object.entries(roles ?? {}).map(([k, i]) => [k, nodes[i]]));
    for (const m of meshes) {
      m.frustumCulled = false;
      for (const x of [m.material].flat()) Object.assign(x, { metalness: 0, roughness: 1, roughnessMap: null, metalnessMap: null }); // 그림 같은 캐릭터라 번들거리지 않게 한다
    }

    // 키를 1로, 발을 바닥 가운데에, 앞을 화면 쪽으로 맞춘다. 왼팔이 있는 쪽이 캐릭터의 왼쪽이다
    const side = bones.armL && bones.armR ? at(bones.armL).sub(at(bones.armR)) : new THREE.Vector3(1, 0, 0);
    const size = new THREE.Box3().setFromObject(model, true);
    const middle = bones.hips ? at(bones.hips) : size.getCenter(new THREE.Vector3());
    const stand = new THREE.Group();
    stand.rotation.y = -Math.round(Math.atan2(-side.z, side.x) / (Math.PI / 2)) * (Math.PI / 2); // 파일은 축을 보고 서 있다. 조금 돌아간 것은 무시한다
    stand.scale.setScalar(1 / Math.max(size.max.y - size.min.y, roles ? 0 : Math.max(size.max.x - size.min.x, size.max.z - size.min.z) / 0.6));
    model.position.sub(new THREE.Vector3(middle.x, size.min.y, middle.z));
    stand.add(model);
    const whole = new THREE.Group();
    whole.add(stand);
    scene.add(whole, new THREE.AmbientLight(0xffffff, 2.5));
    const sun = new THREE.DirectionalLight(0xfff4ea, 1.1);
    sun.position.set(-1.2, 2, 3);
    scene.add(sun);
    scene.updateMatrixWorld(true);

    // 팔다리와 같은 관절에서 나란히 나온 보조 뼈(소매, 바지 등)는 팔다리를 따라가게 한다
    for (const arm of ['armL', 'armR', 'thighL', 'thighR', 'calfL', 'calfR'].map((k) => bones[k])) for (const o of arm?.parent.children.filter((x) => x.isBone && x !== arm && at(x).distanceTo(at(arm)) < 0.01) ?? []) arm.attach(o);
    // 뼈마다 처음 각도와, 화면 기준으로 돌리기 위한 부모의 각도를 적어 둔다
    const rest = new Map(Object.values(bones).map((b) => { const p = b.parent.getWorldQuaternion(new THREE.Quaternion()); return [b, { q: b.quaternion.clone(), p, back: p.clone().invert() }]; }));
    const e = new THREE.Euler();
    const q = new THREE.Quaternion();
    let turns = new Map();
    // x: 앞으로 숙임, y: 화면 오른쪽으로 돌림, z: 화면 오른쪽으로 기울임(도). 없는 뼈의 몫은 이웃한 뼈가 한다
    function bend(role, x, y, z) {
      const b = bones[role] ?? bones[{ neck: 'head', chest: 'waist' }[role]];
      if (b) turns.set(b, (turns.get(b) ?? [0, 0, 0]).map((v, i) => v + [x, y, z][i]));
    }
    function bendAll() {
      for (const [b, [x, y, z]] of turns) {
        const r = rest.get(b);
        q.setFromEuler(e.set(x * RAD, y * RAD, -z * RAD, 'YXZ'));
        b.quaternion.copy(r.back).multiply(q).multiply(r.p).multiply(r.q);
      }
      turns = new Map();
    }

    // ---- 다리 ---- 발은 디딘 자리에 두고 골반을 따라 허벅지와 종아리를 돌린다
    let legs = null;
    if (bones.footL && bones.footR) {
      legs = Object.fromEntries(['L', 'R'].map((s) => {
        const [a, b, c] = [bones[`thigh${s}`], bones[`calf${s}`], bones[`foot${s}`]].map(at);
        const [line, off] = [c.clone().sub(a), b.clone().sub(a)];
        return [s, { hip: a, foot: c.toArray(), up: a.distanceTo(b), low: b.distanceTo(c), d: line.length(), a: off.clone().normalize(), b: c.clone().sub(b).normalize(), off: off.projectOnPlane(line.normalize()).toArray() }];
      }));
      // 앉거나 다리를 벌린 모양이면 디딜 수 없다
      if (['L', 'R'].some((s) => legs[s].d < 0.9 * (legs[s].up + legs[s].low) || legs[s].hip.y - legs[s].foot[1] < 0.9 * legs[s].d)) legs = null;
    }
    const steps = createSteps();
    const UP = new THREE.Vector3(0, 1, 0);
    const [turnTo, aim, own] = [new THREE.Quaternion(), new THREE.Quaternion(), new THREE.Quaternion()];
    const [was, go] = [new THREE.Vector3(), new THREE.Vector3()];
    // 뼈를 처음 모양에서 세로축으로 yaw만큼 돌리고, from 쪽이던 것을 way 쪽으로 향하게 한다(화면 기준)
    function point(b, yaw, from, way) {
      const r = rest.get(b);
      turnTo.setFromAxisAngle(UP, yaw * RAD);
      if (from) turnTo.premultiply(aim.setFromUnitVectors(was.copy(from).applyQuaternion(turnTo), go.fromArray(way)));
      b.quaternion.copy(b.parent.getWorldQuaternion(own).invert()).multiply(turnTo).multiply(r.p).multiply(r.q);
    }
    function moveLegs(feet, hop) {
      for (const s of ['L', 'R']) feet[s].up = Math.max(0, hop);
      const joints = Object.fromEntries(['L', 'R'].map((s) => [s, at(bones[`thigh${s}`]).toArray()]));
      const to = plant(legs, joints, feet);
      whole.position.y += to.drop;
      for (const s of ['L', 'R']) {
        point(bones[`thigh${s}`], (feet[s].yaw + whole.rotation.y / RAD) / 2, legs[s].a, to[s].upper);
        point(bones[`calf${s}`], feet[s].yaw, legs[s].b, to[s].fore);
        point(bones[`foot${s}`], feet[s].yaw);
      }
    }

    // ---- 팔 ---- 펴 있는 팔만 손의 자리를 정해 움직인다. 팔짱을 낀 모양은 팔을 펴면 몸이 찢어진다
    const arms = ['L', 'R'].flatMap((s) => {
      const [arm, fore, hand] = [bones[`arm${s}`], bones[`fore${s}`], bones[`hand${s}`]];
      if (!hand) return [];
      const [a, b, c] = [arm, fore, hand].map(at);
      const [up, low, out] = [a.distanceTo(b), b.distanceTo(c), s === 'L' ? 1 : -1];
      if (a.distanceTo(c) < 0.85 * (up + low) || (c.x - a.x) * out < -0.1 * (up + low)) return [];
      return [{ s, arm, fore, hand, up, low, out, from: a, a: b.clone().sub(a).normalize(), b: c.clone().sub(b).normalize() }];
    });
    spread = Math.max(spread, ...arms.map((x) => 2 * Math.abs(at(x.arm).x) + 1.7 * (x.up + x.low)));
    const crossed = ['armL', 'armR'].filter((k) => bones[k] && !arms.some((x) => x.arm === bones[k]));
    const [first, second] = [new THREE.Quaternion(), new THREE.Quaternion()];
    const to = new THREE.Vector3();
    let body = null; // 팔을 뺀 몸의 폭과 두께
    if (arms.length) {
      const mine = new Set();
      for (const x of arms) x.arm.traverse((o) => mine.add(o));
      const [torso, v] = [[], new THREE.Vector3()];
      for (const x of arms) x.sizes = [];
      for (const m of meshes) {
        const { position, skinIndex, skinWeight } = m.geometry.attributes;
        let own = m;
        while (own && !mine.has(own)) own = own.parent;
        for (let i = 0; i < position.count; i += 1) {
          let bone = own;
          if (m.isSkinnedMesh) { let most = -1; for (let j = 0; j < 4; j += 1) if (skinWeight.getComponent(i, j) > most) { most = skinWeight.getComponent(i, j); bone = m.skeleton.bones[skinIndex.getComponent(i, j)]; } }
          m.getVertexPosition(i, v).applyMatrix4(m.matrixWorld);
          if (!mine.has(bone)) torso.push(v.x, v.y, v.z);
          for (const x of arms) if (bone === x.hand) x.sizes.push(v.distanceTo(at(x.hand)));
        }
      }
      body = outline(torso);
      for (const x of arms) x.size = x.sizes.sort((a, b) => a - b)[Math.floor(x.sizes.length * 0.8)] ?? 0.15 * x.low;
    }
    const waist = bones.waist ? at(bones.waist).y : 0.5;
    // 자세가 정한 손의 자리를 이 캐릭터의 몸 밖으로 옮긴다
    const bodyLean = (bent, y) => Math.sin(Math.max(0, bent) * RAD) * Math.max(0, waist - y);
    function aside(v, bent, { s, up, low, out, from, size }) {
      const h = from.toArray().map((x, i) => x + v[`${s}${'xyz'[i]}`] * (i ? 1 : out) * (up + low));
      return clear(h, body, out, size, bodyLean(bent, h[1]), Math.min(1, Math.max(0, 5 * v[`${s}z`] - 0.5)));
    }
    function outside(goal, bent) {
      for (const x of arms) {
        const { s, up, low, out, from, size } = x;
        const way = around({ from: from.toArray(), h: aside(goal, bent, x), up, low, side: out, r: size * 0.6 }, body, { y: waist, k: Math.sin(Math.max(0, bent) * RAD) });
        for (const i of [0, 1, 2]) {
          goal[`${s}${'xyz'[i]}`] = (way.t[i] * (i ? 1 : out)) / (up + low);
          goal[`${s}e${i}`] = way.elbow[i];
        }
      }
      return goal;
    }
    function moveArms(v) {
      for (const x of arms) {
        const { s, arm, fore, up, low, out, from, a, b } = x;
        const go = reach(aside(v, v.lean, x).map((n, i) => n - from.toArray()[i]), up, low, [v[`${s}e0`] * out, v[`${s}e1`], v[`${s}e2`]]);
        first.setFromUnitVectors(a, to.fromArray(go.upper));
        const [ra, rf] = [rest.get(arm), rest.get(fore)];
        arm.quaternion.copy(ra.back).multiply(first).multiply(ra.p).multiply(ra.q);
        second.setFromUnitVectors(b.clone().applyQuaternion(first), to.fromArray(go.fore)).multiply(first); // 팔꿈치에서 더 도는 만큼
        fore.quaternion.copy(rf.back).multiply(first.invert()).multiply(second).multiply(rf.p).multiply(rf.q);
      }
    }

    // ---- 파일에 든 표정 ----
    const faces = meshes.flatMap((m) => { const f = m.userData.faces ?? readFaces(Object.keys(m.morphTargetDictionary ?? {})); return f && m.morphTargetInfluences ? [{ on: m.morphTargetInfluences, f }] : []; });
    const can = (name) => faces.some((x) => x.f[name]);
    function wear(want) { // { 표정: 0~1 }
      for (const { on, f } of faces) {
        on.fill(0);
        for (const [name, v] of Object.entries(want)) for (const [i, w] of Object.entries(f[name] ?? {})) on[i] = Math.max(on[i], v * w);
      }
    }

    // ---- 얼굴에 붙이는 그림 ----
    const headAt = bones.head ? at(bones.head) : new THREE.Vector3();
    const big = (1 - headAt.y) / HEAD; // 머리가 큰 캐릭터는 얼굴도 크다
    const FACE = { y: headAt.y + 0.05 * big, x: headAt.x, half: 0.09 * big }; // 얼굴 사진의 가운데와 반쪽 크기
    const ray = new THREE.Raycaster();
    const spot = (u, v) => { // 얼굴 사진의 자리(0~1)를 얼굴 위의 점으로
      ray.set(new THREE.Vector3(FACE.x + (u - 0.5) * 2 * FACE.half, FACE.y + (0.5 - v) * 2 * FACE.half, 5), new THREE.Vector3(0, 0, -1));
      return ray.intersectObjects(meshes, false)[0]?.point ?? null;
    };
    // 정면에서 찍는다. 자리는 화면 기준, 크기는 점의 수
    function shoot({ left, right, top, bottom }, width, height, back) {
      const eye = new THREE.OrthographicCamera(left, right, top, bottom, 0.1, 10);
      eye.position.set(0, 0, 5);
      const [old, ratio] = [renderer.getSize(new THREE.Vector2()), renderer.getPixelRatio()];
      scene.updateMatrixWorld(true);
      renderer.setPixelRatio(1);
      renderer.setSize(width, height, false);
      renderer.render(scene, eye);
      const c = Object.assign(document.createElement('canvas'), { width, height });
      const g = c.getContext('2d', { willReadFrequently: true });
      if (back) { g.fillStyle = back; g.fillRect(0, 0, width, height); }
      g.drawImage(renderer.domElement, 0, 0);
      renderer.setPixelRatio(ratio);
      renderer.setSize(old.x, old.y, false);
      return g;
    }
    // 처음 자세의 얼굴
    function portrait(px) {
      for (const [b, r] of rest) b.quaternion.copy(r.q);
      whole.rotation.set(0, 0, 0);
      whole.position.set(0, 0, 0);
      wear({});
      for (const x of stickers) x.m.visible = false;
      drawn = {};
      return shoot({ left: FACE.x - FACE.half, right: FACE.x + FACE.half, top: FACE.y + FACE.half, bottom: FACE.y - FACE.half }, px, px, '#fff');
    }
    // 얼굴 앞쪽 그물만 화면 자리로 구워 둔다. 얼굴 면보다 앞에 나온 앞머리는 뺀다
    let shell = null;
    function bake(front) {
      const v = new THREE.Vector3();
      const keep = [];
      for (const mesh of meshes) {
        const { attributes: { position }, index } = mesh.geometry;
        const spots = new Float32Array(position.count * 3);
        for (let i = 0; i < position.count; i += 1) mesh.getVertexPosition(i, v).applyMatrix4(mesh.matrixWorld).toArray(spots, i * 3);
        const near = (k) => Math.abs(spots[k * 3] - FACE.x) < FACE.half && Math.abs(spots[k * 3 + 1] - FACE.y) < FACE.half && spots[k * 3 + 2] > headAt.z && spots[k * 3 + 2] < front + 0.02 * big;
        for (let i = 0; i < (index ?? position).count; i += 3) {
          const t = [0, 1, 2].map((n) => (index ? index.getX(i + n) : i + n));
          if (t.every(near)) for (const k of t) keep.push(spots[k * 3], spots[k * 3 + 1], spots[k * 3 + 2]);
        }
      }
      const g = new THREE.BufferGeometry();
      g.setAttribute('position', new THREE.BufferAttribute(new Float32Array(keep), 3));
      g.computeVertexNormals();
      return new THREE.Mesh(g);
    }
    let stickers = [];
    let drawn = {}; // 지금 그려 둔 모양. 바뀔 때만 다시 그린다
    function sticker(name, point, w, h, roll, skin, paint, part = 1) { // roll: 화면에서 시계 방향(라디안), part: 그림 너비에서 그리는 입의 몫
      const g = new DecalGeometry(shell, point, new THREE.Euler(0, 0, -roll), new THREE.Vector3(w, h, 0.03 * big));
      if (!g.attributes.position.count) return;
      const canvas = Object.assign(document.createElement('canvas'), { width: 192, height: Math.round((192 * h) / w) });
      const map = new THREE.CanvasTexture(canvas);
      map.colorSpace = THREE.SRGBColorSpace;
      const m = new THREE.Mesh(g, new THREE.MeshBasicMaterial({ map, transparent: true, depthWrite: false, polygonOffset: true, polygonOffsetFactor: -4, polygonOffsetUnits: -4 }));
      m.renderOrder = 1;
      m.visible = false;
      bones.head.attach(m);
      stickers.push({ name, m, map, g: canvas.getContext('2d'), w: canvas.width, h: canvas.height, skin, paint, part });
    }
    // 가장자리가 옅어지는 살색. 아래의 입술 선이나 눈을 덮는다. 볼의 붉은 기와 그늘이 이어지게 왼쪽, 가운데, 오른쪽의 색을 잇는다
    function cover({ g, w, h, skin }, tall = 1) {
      g.save();
      g.translate(w / 2, h / 2);
      g.scale(w / 2, (tall * h) / 2);
      const [tone, edge] = [g.createLinearGradient(-1, 0, 1, 0), g.createRadialGradient(0, 0, 0.75, 0, 0, 1)];
      skin.forEach((c, i) => tone.addColorStop(0.1 + 0.4 * i, `rgb(${c})`));
      edge.addColorStop(0, '#000');
      edge.addColorStop(1, '#0000');
      g.fillStyle = tone;
      g.fillRect(-1, -1, 2, 2);
      g.globalCompositeOperation = 'destination-in';
      g.fillStyle = edge;
      g.fillRect(-1, -1, 2, 2);
      g.restore();
    }
    function paintMouth(s, open) {
      const { g, w, h } = s;
      cover(s, Math.min(1, 0.3 + 0.6 * open)); // 코까지 덮지 않게 벌린 만큼만 덮는다
      const [rx, ry] = [w * s.part * (0.27 - 0.06 * open), h * (0.04 + 0.23 * open)];
      const lips = () => { g.beginPath(); g.ellipse(w / 2, h / 2, rx, ry, 0, 0, 7); };
      g.save();
      lips();
      g.fillStyle = '#7a2430';
      g.fill();
      g.clip();
      g.beginPath();
      g.ellipse(w / 2, h / 2 + ry * 0.95, rx * 0.8, ry * 0.8, 0, 0, 7);
      g.fillStyle = '#e07a80';
      g.fill();
      g.restore();
      lips();
      g.lineWidth = 2;
      g.strokeStyle = '#8a4a4a';
      g.stroke();
    }
    function paintEye(s) { // 감은 눈
      const { g, w, h } = s;
      cover(s);
      g.beginPath();
      g.ellipse(w / 2, h * 0.5, w * 0.31, h * 0.15, 0, 0.12 * Math.PI, 0.88 * Math.PI);
      g.lineWidth = h * 0.045;
      g.lineCap = 'round';
      g.strokeStyle = '#3a2628';
      g.stroke();
    }
    function show(name, v) { // v: 0이면 감춘다
      if (drawn[name] === v) return;
      drawn[name] = v;
      for (const s of stickers) {
        if (s.name !== name) continue;
        s.m.visible = v > 0;
        if (!v) continue;
        s.g.clearRect(0, 0, s.w, s.h);
        s.paint(s, v);
        s.map.needsUpdate = true;
      }
    }
    function setFace(f) {
      for (const x of stickers) { x.m.removeFromParent(); x.m.geometry.dispose(); x.m.material.dispose(); x.map.dispose(); }
      stickers = [];
      drawn = {};
      if (!f?.mouth || !bones.head || can('open')) return;
      const shot = portrait(512);
      f = snap(shot.getImageData(0, 0, 512, 512), f);
      const roll = f.mouth.roll ?? 0;
      const lip = spot(f.mouth.x, f.mouth.y);
      if (!lip) return;
      // (u, v)와 그 양옆 d만큼 떨어진 곳의 살색. 속눈썹이나 점에 끌리지 않게 가운데 값을 쓴다
      const skin = (u, v, d) => [-d, 0, d].map((x) => {
        const { data } = shot.getImageData(Math.round((u + x) * 512) - 4, Math.round(v * 512) - 4, 9, 9);
        return [0, 1, 2].map((c) => data.filter((_, i) => i % 4 === c).sort()[40]).join();
      });
      const wide = 2 * FACE.half;
      shell = bake(lip.z);
      const w = Math.min(0.2, f.mouth.width) * wide * 1.9;
      const whole = Math.max(w, f.mouth.width * wide * 1.3); // 넓은 입은 선의 양 끝까지 덮는다
      const room = f.left && f.right ? f.mouth.y - (f.left.y + f.right.y) / 2 : 1; // 눈에서 입까지
      sticker('mouth', lip, whole, Math.min(w * 0.72, 1.5 * room * wide), roll, skin(f.mouth.x, f.mouth.y + Math.min(0.2, f.mouth.width) * 0.35, f.mouth.width * 0.4), paintMouth, w / whole);
      for (const e of EYES && !can('blink') ? [f.left, f.right] : []) {
        const point = e && spot(e.x, e.y);
        if (point) sticker('eyes', point, e.width * wide * 1.35, e.height * wide * 1.35, roll, skin(e.x, e.y + e.height * 0.85, e.width * 0.4), paintEye);
      }
      shell.geometry.dispose();
      shell = null;
    }
    setFace(face);

    box.append(renderer.domElement);
    Object.assign(renderer.domElement, { ariaLabel: '3D AI 진행자', role: 'img' });
    watchSize.observe(box);
    renderer.domElement.addEventListener('webglcontextlost', () => { if (live) onSlow(0); });
    resize();
    const smooth = glide(95, FOLLOW);
    const lean = glide(60);
    let last = 0;
    let count = 0;
    let began = 0;
    let fps = null;
    function move(p, now, dt) {
      const mood = Object.fromEntries(['happy', 'relaxed', 'sad', 'surprised'].map((k) => [k, p.face === k ? 0.6 : 0]));
      const goal = share(p, { legs, face: can(p.face), calm });
      const reachTo = hands(p.pose, now);
      for (const s of ['L', 'R']) if (reachTo[`${s}y`] > -0.5) reachTo[`${s}y`] -= 0.06 * goal.beat; // 든 손도 말의 힘을 따라간다
      const v = smooth({ ...goal, ...mood, ...outside(reachTo, p.solid.bend), lean: p.solid.bend }, dt, p.speed);
      const air = calm ? 0 : breath(now);
      const { yaw, on, feet } = legs ? steps(v.turn, dt, p.speed) : { yaw: v.turn, on: 0 };
      const { weight } = lean({ weight: v.weight * (1 - Math.abs(on)) + on }, dt, p.speed); // 발을 옮길 때는 디딘 발에 싣는다
      if (roles) whole.rotation.y = yaw * RAD;
      else whole.rotation.set((v.waistX + v.neckX + 2 * v.beat) * RAD, (yaw + v.waistY + v.neckY) * RAD, -(1.4 * v.waistZ + v.headZ + weight) * RAD); // 뼈대가 없으면 몸 전체를 움직인다
      whole.position.set(legs ? 0.4 * weight * Math.abs(legs.L.foot[0]) : 0, v.hop, legs ? -0.0012 * v.waistX : 0);
      if (legs) bend('hips', 0, 0, -1.8 * weight);
      bend('waist', v.waistX, v.waistY, v.waistZ + (legs ? 2.6 : 0.8) * weight);
      bend('chest', v.chestX - 0.7 * air + 1.2 * v.beat, v.chestY, v.chestZ);
      bend('neck', v.neckX + 0.3 * air + 1.5 * v.beat, v.neckY, v.neckZ - 0.4 * weight);
      bend('head', v.headX + 3 * v.beat, v.headY, v.headZ - 0.4 * weight);
      for (const k of crossed) bend(k, -v.arms - 0.4 * air - 1.2 * v.beat, 0, 0);
      bendAll();
      if (legs) moveLegs(feet, v.hop);
      moveArms(v);
      const open = Math.round(p.mouth * 6) / 6;
      const blink = !calm && v.happy < 0.3 && (now % 4300 < 130 || now % 11700 < 130) ? 1 : 0;
      wear({ ...Object.fromEntries(Object.keys(mood).map((k) => [k, v[k]])), open: p.mouth, blink });
      show('mouth', open > 0.1 ? open : 0);
      show('eyes', blink);
    }
    return {
      setFace,
      bones, move, scene, camera, renderer,
      why, // 뼈를 움직이지 못하는 까닭. 움직일 수 있으면 빈 글
      arms: arms.length > 0,
      legs: Boolean(legs),
      needsFace: Boolean(bones.head) && !can('open'), // 입의 자리를 찾아야 하는가
      get hasFace() { return can('open') || stickers.length > 0; },
      get fps() { return fps; },
      draw(p, now) {
        const t = performance.now();
        const dt = t - last;
        last = t;
        move(p, now, dt);
        renderer.render(scene, camera);
        // 보이는 동안의 빠르기를 3초마다 잰다. 가려진 화면은 세지 않는다
        if (dt > 500) { began = t; count = 0; return; }
        count += 1;
        if (t - began > 3000) { fps = (1000 * count) / (t - began); began = t; count = 0; if (fps < SLOW_FPS) onSlow(fps); }
      },
      // 입과 눈의 자리를 찾을 때 쓰는 얼굴 사진(PNG)
      photo: () => new Promise((r) => { portrait(768).canvas.toBlob(r, 'image/png'); }),
      // 기본 자세로 선 온몸(투명한 PNG). 2D로 보일 때와 겉모습을 보고 고를 때 쓴다
      full() {
        move({ ...pose(null, 0), life: STILL }, 0, 1e6);
        const box = new THREE.Box3().setFromObject(whole, true);
        const [wide, tall] = [Math.max(-box.min.x, box.max.x) + 0.02, box.max.y + 0.02];
        const g = shoot({ left: -wide, right: wide, top: tall, bottom: -0.02 }, Math.round((1024 * 2 * wide) / (tall + 0.02)), 1024);
        return new Promise((r) => { g.canvas.toBlob(r, 'image/png'); });
      },
      resize,
      dispose,
      el: renderer.domElement,
    };
  } catch (err) { dispose(); throw err; }
}
