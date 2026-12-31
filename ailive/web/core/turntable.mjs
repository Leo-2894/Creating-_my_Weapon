// 3D 상품을 돌려 보는 자리. 끌면 돌고, 진행자가 시키면 뒷면이나 한 바퀴를 보여 준다.
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { MeshoptDecoder } from 'meshoptimizer/decoder';

const ENOUGH = Math.PI / 4; // 이만큼 돌려야 돌려 본 것으로 센다
const EASE_MS = 900;
const calm = globalThis.matchMedia?.('(prefers-reduced-motion: reduce)').matches;

// 바닥에 놓인 옅은 그림자
function shadow(y) {
  const c = Object.assign(document.createElement('canvas'), { width: 128, height: 128 });
  const g = c.getContext('2d');
  const fade = g.createRadialGradient(64, 64, 0, 64, 64, 64);
  fade.addColorStop(0, 'rgba(43, 27, 15, .42)');
  fade.addColorStop(1, 'rgba(43, 27, 15, 0)');
  g.fillStyle = fade;
  g.fillRect(0, 0, 128, 128);
  const flat = new THREE.Mesh(new THREE.PlaneGeometry(1.2, 1.2), new THREE.MeshBasicMaterial({ map: new THREE.CanvasTexture(c), transparent: true, depthWrite: false }));
  flat.rotation.x = -Math.PI / 2;
  flat.position.y = y;
  return flat;
}

export async function createTurntable(box, url, { onSpin = () => {} } = {}) {
  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true }); // WebGL이 없으면 던진다. 부른 쪽이 사진을 보인다
  let live = true;
  let frame = 0;
  let resize = () => {};
  const watchSize = new ResizeObserver(() => resize());
  function dispose() {
    live = false;
    cancelAnimationFrame(frame);
    watchSize.disconnect();
    renderer.dispose();
    renderer.forceContextLoss();
    renderer.domElement.remove();
  }
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(32, 1, 0.01, 50);
  let spin = 0; // 진행자가 돌리는 각도
  try {
    const { scene: model } = await new GLTFLoader().setMeshoptDecoder(MeshoptDecoder).loadAsync(url);
    const bounds = new THREE.Box3().setFromObject(model);
    const size = Math.max(...bounds.getSize(new THREE.Vector3()).toArray());
    model.position.sub(bounds.getCenter(new THREE.Vector3()));
    const table = new THREE.Group();
    table.add(model);
    table.scale.setScalar(1 / size); // 원본 그대로 넣은 파일도 크기를 맞춘다
    scene.add(table);
    const low = -bounds.getSize(new THREE.Vector3()).y / size / 2; // 상품의 아래 끝
    scene.add(shadow(low));
    scene.environment = new THREE.PMREMGenerator(renderer).fromScene(new RoomEnvironment()).texture;
    const sun = new THREE.DirectionalLight(0xffffff, 1.5);
    sun.position.set(2, 3, 4);
    scene.add(sun);

    camera.position.set(0, 0.45, 2.7);
    const controls = new OrbitControls(camera, renderer.domElement);
    Object.assign(controls, { enablePan: false, enableZoom: false, enableDamping: !calm });
    let last = null;
    let turned = 0;
    let touched = -1e9;
    controls.addEventListener('start', () => { last = controls.getAzimuthalAngle(); turned = 0; });
    controls.addEventListener('change', () => {
      if (last === null) return;
      touched = performance.now();
      const now = controls.getAzimuthalAngle();
      turned += Math.abs(Math.atan2(Math.sin(now - last), Math.cos(now - last)));
      last = now;
      if (turned >= ENOUGH) { turned = -Infinity; onSpin(); }
    });
    controls.addEventListener('end', () => { last = null; });

    let move = null; // { from, to, at, ms }
    const angle = (t) => { if (!move) return spin; const u = Math.min(1, (t - move.at) / move.ms); return move.from + (move.to - move.from) * (1 - (1 - u) ** 3); };
    // view: front, back, turn. 뒷면은 손님이 돌려 둔 만큼을 되돌려 뒤가 앞을 보게 한다.
    function show(view) {
      const t = performance.now();
      if (view === 'front' && t - touched < 5000) return; // 손님이 돌려 보는 중이면 그대로 둔다
      const from = angle(t);
      if (view !== 'front') controls.reset();
      const base = 2 * Math.PI * Math.round(from / (2 * Math.PI));
      spin = view === 'back' ? base + Math.PI : view === 'turn' ? base + 2 * Math.PI : base;
      move = { from, to: spin, at: t, ms: calm ? 1 : view === 'turn' ? 4000 : EASE_MS };
    }
    resize = () => {
      const { clientWidth: w, clientHeight: h } = box;
      if (!w || !h) return;
      renderer.setPixelRatio(Math.min(2, devicePixelRatio));
      renderer.setSize(w, h);
      camera.aspect = w / h;
      camera.fov = w < h ? 2 * Math.atan(Math.tan(Math.PI / 11) * (h / w)) * (180 / Math.PI) : 32;
      camera.clearViewOffset();
      const front = camera.clone(); // 손님이 돌려 둔 만큼은 빼고 센다
      front.position.set(0, 0.45, 2.7);
      front.lookAt(0, 0, 0);
      front.updateMatrixWorld();
      // 상품의 아래 끝이 칸의 아래 끝에 오게 내린다. 사진과 캐릭터의 발과 같은 높이다
      const down = Math.max(0, (new THREE.Vector3(0, low, 0).project(front).y + 0.94) / 2) * h;
      camera.setViewOffset(w, h, 0, -down, w, h);
    };
    controls.saveState();
    Object.assign(renderer.domElement, { tabIndex: 0, ariaLabel: '3D 상품. 끌거나 좌우 화살표로 돌려 보세요.', role: 'img' });
    renderer.domElement.addEventListener('keydown', (e) => {
      const way = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
      if (!way) return;
      e.preventDefault();
      const from = angle(performance.now());
      spin += (way * Math.PI) / 6;
      touched = performance.now();
      move = { from, to: spin, at: touched, ms: calm ? 1 : 250 };
      turned += Math.PI / 6;
      if (turned >= ENOUGH) { turned = -Infinity; onSpin(); }
    });
    box.append(renderer.domElement);
    watchSize.observe(box);
    resize();
    (function draw(t = performance.now()) {
      if (!live) return;
      const sway = calm || t - touched < 5000 ? 0 : 0.18 * Math.sin(t / 2600);
      table.rotation.y = angle(t) + sway;
      controls.update();
      renderer.render(scene, camera);
      frame = requestAnimationFrame(draw);
    })();
    return { show, dispose, get angle() { return angle(performance.now()); }, el: renderer.domElement };
  } catch (e) { dispose(); throw e; }
}
