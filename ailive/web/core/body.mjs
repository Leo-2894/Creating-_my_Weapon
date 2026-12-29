// 3D 진행자(LC-100). 2D와 같은 값(pose)을 받아 뼈를 돌린다. 입과 눈꺼풀은 얼굴에 붙인 그림이다.
import * as THREE from 'three';
import { DecalGeometry } from 'three/addons/geometries/DecalGeometry.js';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { MeshoptDecoder } from 'meshoptimizer/decoder';
import { breath, glide } from './stage.mjs';

const NEED = ['Hip', 'Waist', 'Spine01', 'Spine02', 'NeckTwist01', 'Head', 'L_Upperarm', 'R_Upperarm', 'L_Foot', 'L_ToeBase', 'R_Foot', 'R_ToeBase'];
const RAD = Math.PI / 180;
const SLOW_FPS = 20;
const EYES = true; // 눈 깜빡임
const calm = globalThis.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
const at = (o) => o.getWorldPosition(new THREE.Vector3());

export async function createBody(box, url, face, { onSlow = () => {} } = {}) {
  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true }); // WebGL이 없으면 던진다. 부른 쪽이 2D로 바꾼다
  const watchSize = new ResizeObserver(() => resize());
  let live = true;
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
    // 키 1과 폭 0.62가 모두 들어오게 물러난다
    camera.position.set(0, 0.5, Math.max(1.08, 0.62 / camera.aspect) / (2 * Math.tan((camera.fov * RAD) / 2)));
    camera.updateProjectionMatrix();
  }
  try {
    const { scene: model } = await new GLTFLoader().setMeshoptDecoder(MeshoptDecoder).loadAsync(url);
    if (!live) throw new Error('닫힌 화면');
    const bones = {};
    let mesh = null;
    model.traverse((o) => { if (o.isBone) bones[o.name] = o; if (o.isSkinnedMesh) mesh = o; });
    const missing = NEED.filter((n) => !bones[n]);
    if (!mesh || missing.length) throw new Error(`움직일 수 없는 뼈대입니다(${missing.join(', ') || '그물 없음'}).`);
    mesh.frustumCulled = false;
    Object.assign(mesh.material, { metalness: 0, roughness: 1, roughnessMap: null, metalnessMap: null }); // 그림 같은 캐릭터라 번들거리지 않게 한다

    // 키를 1로, 발을 바닥 가운데에, 앞(발끝이 보는 쪽)을 화면 쪽으로 맞춘다
    model.updateMatrixWorld(true);
    const front = at(bones.L_ToeBase).sub(at(bones.L_Foot)).add(at(bones.R_ToeBase).sub(at(bones.R_Foot)));
    const size = new THREE.Box3().setFromObject(model, true);
    const tall = size.max.y - size.min.y;
    const stand = new THREE.Group();
    stand.rotation.y = -Math.round(Math.atan2(front.x, front.z) / (Math.PI / 2)) * (Math.PI / 2); // 파일은 축을 보고 서 있다. 발끝이 조금 돌아간 것은 무시한다
    stand.scale.setScalar(1 / tall);
    const hip = at(bones.Hip);
    model.position.sub(new THREE.Vector3(hip.x, size.min.y, hip.z));
    stand.add(model);
    const whole = new THREE.Group();
    whole.add(stand);
    scene.add(whole, new THREE.AmbientLight(0xffffff, 2.5));
    const sun = new THREE.DirectionalLight(0xfff4ea, 1.1);
    sun.position.set(-1.2, 2, 3);
    scene.add(sun);
    scene.updateMatrixWorld(true);

    // 뼈마다 처음 각도와, 화면 기준으로 돌리기 위한 부모의 각도를 적어 둔다
    const rest = Object.fromEntries(NEED.map((n) => { const p = bones[n].parent.getWorldQuaternion(new THREE.Quaternion()); return [n, { q: bones[n].quaternion.clone(), p, back: p.clone().invert() }]; }));
    const e = new THREE.Euler();
    const q = new THREE.Quaternion();
    // x: 앞으로 숙임, y: 화면 오른쪽으로 돌림, z: 화면 오른쪽으로 기울임(도)
    function bendBone(name, x, y, z) {
      const r = rest[name];
      q.setFromEuler(e.set(x * RAD, y * RAD, -z * RAD, 'YXZ'));
      bones[name].quaternion.copy(r.back).multiply(q).multiply(r.p).multiply(r.q);
    }

    // ---- 얼굴에 붙이는 그림 ----
    const headAt = at(bones.Head);
    const FACE = { y: headAt.y + 0.05, x: headAt.x, half: 0.09 }; // 얼굴 사진의 가운데와 반쪽 크기
    const ray = new THREE.Raycaster();
    const spot = (u, v) => { // 얼굴 사진의 자리(0~1)를 얼굴 위의 점으로
      ray.set(new THREE.Vector3(FACE.x + (u - 0.5) * 2 * FACE.half, FACE.y + (0.5 - v) * 2 * FACE.half, 5), new THREE.Vector3(0, 0, -1));
      return ray.intersectObject(mesh, false)[0]?.point ?? null;
    };
    // 처음 자세의 얼굴을 정면에서 찍는다
    function portrait(px) {
      const eye = new THREE.OrthographicCamera(-FACE.half, FACE.half, FACE.half, -FACE.half, 0.1, 10);
      eye.position.set(FACE.x, FACE.y, 5);
      const [old, ratio] = [renderer.getSize(new THREE.Vector2()), renderer.getPixelRatio()];
      for (const n of NEED) bones[n].quaternion.copy(rest[n].q);
      whole.rotation.y = whole.position.y = 0;
      scene.updateMatrixWorld(true);
      for (const x of stickers) x.m.visible = false;
      renderer.setPixelRatio(1);
      renderer.setSize(px, px, false);
      renderer.render(scene, eye);
      const c = Object.assign(document.createElement('canvas'), { width: px, height: px });
      const g = c.getContext('2d', { willReadFrequently: true });
      g.fillStyle = '#fff';
      g.fillRect(0, 0, px, px);
      g.drawImage(renderer.domElement, 0, 0);
      renderer.setPixelRatio(ratio);
      renderer.setSize(old.x, old.y, false);
      drawn = {};
      return g;
    }
    // 얼굴 앞쪽 그물만 화면 자리로 구워 둔다. 얼굴 면보다 앞에 나온 앞머리는 뺀다
    let shell = null;
    function bake(front) {
      const { position } = mesh.geometry.attributes;
      const { index } = mesh.geometry;
      const v = new THREE.Vector3();
      const spots = new Float32Array(position.count * 3);
      for (let i = 0; i < position.count; i += 1) mesh.getVertexPosition(i, v).applyMatrix4(mesh.matrixWorld).toArray(spots, i * 3);
      const keep = [];
      for (let i = 0; i < index.count; i += 3) {
        const t = [index.getX(i), index.getX(i + 1), index.getX(i + 2)];
        if (t.every((k) => Math.abs(spots[k * 3] - FACE.x) < FACE.half && Math.abs(spots[k * 3 + 1] - FACE.y) < FACE.half && spots[k * 3 + 2] > headAt.z && spots[k * 3 + 2] < front + 0.02)) keep.push(...t);
      }
      const g = new THREE.BufferGeometry();
      g.setAttribute('position', new THREE.BufferAttribute(spots, 3));
      g.setIndex(keep);
      return new THREE.Mesh(g);
    }
    let stickers = [];
    let drawn = {}; // 지금 그려 둔 모양. 바뀔 때만 다시 그린다
    function sticker(name, point, w, h, skin, paint) {
      const g = new DecalGeometry(shell, point, new THREE.Euler(), new THREE.Vector3(w, h, 0.03));
      if (!g.attributes.position.count) return;
      const canvas = Object.assign(document.createElement('canvas'), { width: 192, height: Math.round((192 * h) / w) });
      const map = new THREE.CanvasTexture(canvas);
      map.colorSpace = THREE.SRGBColorSpace;
      const m = new THREE.Mesh(g, new THREE.MeshBasicMaterial({ map, transparent: true, depthWrite: false, polygonOffset: true, polygonOffsetFactor: -4, polygonOffsetUnits: -4 }));
      m.renderOrder = 1;
      m.visible = false;
      bones.Head.attach(m);
      stickers.push({ name, m, map, g: canvas.getContext('2d'), w: canvas.width, h: canvas.height, skin, paint });
    }
    // 가장자리가 옅어지는 살색. 아래의 입술 선이나 눈을 덮는다
    function cover({ g, w, h, skin }) {
      g.save();
      g.translate(w / 2, h / 2);
      g.scale(w / 2, h / 2);
      const r = g.createRadialGradient(0, 0, 0.6, 0, 0, 1);
      r.addColorStop(0, `rgba(${skin},1)`);
      r.addColorStop(1, `rgba(${skin},0)`);
      g.fillStyle = r;
      g.fillRect(-1, -1, 2, 2);
      g.restore();
    }
    function paintMouth(s, open) {
      const { g, w, h } = s;
      cover(s);
      const [rx, ry] = [w * (0.27 - 0.06 * open), h * (0.04 + 0.23 * open)];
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
      g.ellipse(w / 2, h * 0.5, w * 0.33, h * 0.16, 0, 0.12 * Math.PI, 0.88 * Math.PI);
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
      if (!f?.mouth) return;
      const shot = portrait(512);
      const lip = spot(f.mouth.x, f.mouth.y);
      if (!lip) return;
      const skin = (u, v) => [...shot.getImageData(Math.round(u * 512) - 2, Math.round(v * 512) - 2, 5, 5).data].reduce((a, x, i) => { a[i % 4] += x / 25; return a; }, [0, 0, 0, 0]).slice(0, 3).map(Math.round).join();
      const wide = 2 * FACE.half;
      shell = bake(lip.z);
      const w = Math.min(0.2, f.mouth.width) * wide * 1.9;
      sticker('mouth', lip, w, w * 0.72, skin(f.mouth.x, f.mouth.y + f.mouth.width * 0.35), paintMouth);
      for (const e of EYES ? [f.left, f.right] : []) {
        const point = e && spot(e.x, e.y);
        if (point) sticker('eyes', point, e.width * wide * 1.25, e.height * wide * 1.35, skin(e.x, e.y + e.height * 0.85), paintEye);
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
    const smooth = glide(95);
    const wobble = (now, ms) => Math.sin((2 * Math.PI * now) / ms);
    let last = 0;
    let count = 0;
    let began = 0;
    let fps = null;
    function move(p, now, dt) {
      const v = smooth(p.solid, dt);
      const [air, idle] = calm ? [0, 0] : [breath(now), wobble(now, 6100)];
      whole.rotation.y = v.turn * RAD;
      whole.position.y = v.hop;
      bendBone('Waist', v.bend * 0.6, v.twist * 0.5, v.sway * 0.5 + 0.5 * idle);
      bendBone('Spine02', v.bend * 0.4 - 0.7 * air, v.twist * 0.5, v.sway * 0.5);
      bendBone('NeckTwist01', v.nod * 0.4 + 0.3 * air, v.look * 0.45, v.tip * 0.45);
      bendBone('Head', v.nod * 0.6 + (p.talking ? 1.2 * wobble(now, 900) * p.mouth : 0), v.look * 0.55 + 0.8 * idle, v.tip * 0.55);
      for (const n of ['L_Upperarm', 'R_Upperarm']) bendBone(n, -v.arms - 0.4 * air, 0, 0);
      const open = Math.round(p.mouth * 6) / 6;
      show('mouth', open > 0.1 ? open : 0);
      show('eyes', !calm && (now % 4300 < 130 || now % 11700 < 130) ? 1 : 0);
    }
    return {
      setFace,
      bones, mesh, move, scene, camera, renderer,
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
      resize,
      dispose,
      el: renderer.domElement,
    };
  } catch (err) { dispose(); throw err; }
}
