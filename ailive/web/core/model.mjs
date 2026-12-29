// 3D 상품(GLB)을 방송용으로 줄인다. 브라우저 안에서만 한다.
import { WebIO, getBounds } from '@gltf-transform/core';
import { ALL_EXTENSIONS, EXTTextureWebP } from '@gltf-transform/extensions';
import { dedup, flatten, join, meshopt, prune, simplify, weld } from '@gltf-transform/functions';
import { MeshoptDecoder } from 'meshoptimizer/decoder';
import { MeshoptEncoder } from 'meshoptimizer/encoder';
import { MeshoptSimplifier } from 'meshoptimizer/simplifier';
import { readFaces, vrmBones, vrmFaces } from './rig.mjs';

export const GOAL = 5 * 1048576;
// 앞에서부터 해 보고 5MB 이하가 되면 멈춘다. error: 모양이 달라져도 되는 정도(크기에 대한 비율)
const LEVELS = [
  { tris: 120000, side: 1024, quality: 0.85, error: 0.001 },
  { tris: 60000, side: 1024, quality: 0.75, error: 0.004 },
  { tris: 40000, side: 512, quality: 0.75, error: 0.01 },
];

const spans = (doc) => { const { min, max } = getBounds(doc.getRoot().listScenes()[0]); return max.map((v, i) => v - min[i]); };
export function triangles(doc) {
  let n = 0;
  for (const mesh of doc.getRoot().listMeshes()) for (const p of mesh.listPrimitives()) if (p.getMode() === 4) n += (p.getIndices() ?? p.getAttribute('POSITION')).getCount() / 3;
  return Math.round(n);
}
// 줄인 뒤 가로, 세로, 깊이가 큰 변의 2% 넘게 달라졌으면 모양이 망가진 것으로 본다.
export const broken = (before, after) => before.some((v, i) => !(Math.abs(v - after[i]) <= 0.02 * Math.max(...before)));

async function shrinkTextures(doc, { side: most, quality, rest = most }) {
  doc.createExtension(EXTTextureWebP).setRequired(true);
  const colors = new Set(doc.getRoot().listMaterials().map((m) => m.getBaseColorTexture()));
  for (const t of doc.getRoot().listTextures()) {
    const side = colors.has(t) ? most : rest;
    const bitmap = await createImageBitmap(new Blob([t.getImage()], { type: t.getMimeType() }), { premultiplyAlpha: 'none', colorSpaceConversion: 'none' });
    const k = Math.min(1, side / Math.max(bitmap.width, bitmap.height));
    const c = new OffscreenCanvas(Math.max(1, Math.round(bitmap.width * k)), Math.max(1, Math.round(bitmap.height * k)));
    const g = c.getContext('2d');
    g.imageSmoothingQuality = 'high';
    g.drawImage(bitmap, 0, 0, c.width, c.height);
    bitmap.close();
    const blob = await c.convertToBlob({ type: 'image/webp', quality });
    if (k < 1 || blob.size < t.getImage().byteLength) t.setImage(new Uint8Array(await blob.arrayBuffer())).setMimeType('image/webp');
  }
}

// 가운데를 원점에, 가장 긴 변을 1로 맞춘다.
function center(doc) {
  const [scene] = doc.getRoot().listScenes();
  const { min, max } = getBounds(scene);
  const k = 1 / Math.max(...max.map((v, i) => v - min[i]));
  const box = doc.createNode('product').setScale([k, k, k]).setTranslation(max.map((v, i) => (-k * (v + min[i])) / 2));
  for (const node of scene.listChildren()) box.addChild(node);
  scene.addChild(box);
}

// 잠깐 쉬어 화면이 멈춘 것처럼 보이지 않게 한다.
const breathe = () => new Promise((r) => { setTimeout(r); });

// 파일을 여러 번 새로 읽는 함수. 읽지 못하면 까닭을 던진다.
async function reader(file) {
  const bytes = new Uint8Array(await file.arrayBuffer());
  await Promise.all([MeshoptDecoder.ready, MeshoptEncoder.ready, MeshoptSimplifier.ready]);
  const io = new WebIO().registerExtensions(ALL_EXTENSIONS).registerDependencies({ 'meshopt.decoder': MeshoptDecoder, 'meshopt.encoder': MeshoptEncoder });
  return { io, bytes, read: () => io.readBinary(bytes).catch((e) => { throw new Error(/draco/i.test(e.message) ? 'Draco로 압축한 GLB는 줄이지 못합니다. 압축하지 않은 GLB로 내보내 주세요.' : 'GLB를 읽지 못했습니다.'); }) };
}

export async function shrinkModel(file, tell = () => {}) {
  const began = performance.now();
  const { io, read } = await reader(file);
  const first = await read();
  const root = first.getRoot();
  if (!root.listScenes().length || !triangles(first)) throw new Error('모양이 들어 있지 않은 GLB입니다.');
  const from = { bytes: file.size, tris: triangles(first) };
  const shape = spans(first);
  if (!shape.every(Number.isFinite) || !Math.max(...shape)) throw new Error('크기를 알 수 없는 모양입니다.');
  let made = null;
  for (const [i, level] of LEVELS.entries()) {
    tell(`3D를 줄이는 중 (${i + 1}단계)`);
    await breathe();
    for (const thin of [true, false]) { // 모양이 망가지면 면은 그대로 두고 다시 한다
      const doc = await read();
      for (const x of [...doc.getRoot().listAnimations(), ...doc.getRoot().listCameras()]) x.dispose();
      await doc.transform(dedup(), flatten(), join(), weld());
      await breathe();
      if (thin) await doc.transform(simplify({ simplifier: MeshoptSimplifier, ratio: Math.min(1, level.tris / triangles(doc)), error: level.error }));
      if (thin && broken(shape, spans(doc))) continue;
      await breathe();
      await shrinkTextures(doc, level);
      center(doc);
      await doc.transform(prune(), meshopt({ encoder: MeshoptEncoder, level: 'medium' }));
      made = { data: await io.writeBinary(doc), tris: triangles(doc) };
      break;
    }
    if (made.data.byteLength <= GOAL) break;
  }
  const to = { bytes: made.data.byteLength, tris: made.tris };
  const why = to.bytes <= GOAL ? '' : `더 줄이면 모양이 망가져 ${(to.bytes / 1048576).toFixed(1)}MB에서 멈췄습니다. 5MB보다 커서 손님 화면에 늦게 뜰 수 있습니다.`;
  return { blob: new Blob([made.data], { type: 'model/gltf-binary' }), from, to, why, ms: Math.round(performance.now() - began) };
}

// 3D 진행자를 줄인다. 뼈대와 무게값은 그대로 두고, 얼굴이 뭉개지지 않게 색 그림은 크게 남긴다.
// VRM이 따로 적어 둔 뼈와 표정의 이름은 줄이면 사라진다. 뼈와 그물에 옮겨 적는다.
function note(doc, json) {
  const [nodes, meshes, faces] = [doc.getRoot().listNodes(), doc.getRoot().listMeshes(), vrmFaces(json)];
  for (const [bone, i] of Object.entries(vrmBones(json) ?? {})) nodes[i]?.setExtras({ human: bone });
  meshes.forEach((m, i) => {
    const names = m.getExtras().targetNames ?? [];
    const found = readFaces(names, faces[i]);
    m.setExtras(found ? { targetNames: names, faces: found } : { targetNames: names });
  });
}
const BODY = [{ tris: 150000, side: 2048, rest: 1024, quality: 0.85, error: 0.002 }, { tris: 110000, side: 2048, rest: 512, quality: 0.75, error: 0.004 }, { tris: 80000, side: 1024, rest: 512, quality: 0.75, error: 0.01 }];
export async function shrinkBody(file, tell = () => {}) {
  const began = performance.now();
  const { io, bytes, read } = await reader(file);
  const first = await read();
  if (!first.getRoot().listScenes().length || !triangles(first)) throw new Error('모양이 들어 있지 않은 GLB입니다.');
  const json = JSON.parse(new TextDecoder().decode(bytes.subarray(20, 20 + new DataView(bytes.buffer).getUint32(12, true))));
  const from = { bytes: file.size, tris: triangles(first) };
  let made;
  for (const [i, level] of BODY.entries()) {
    tell(`3D 진행자를 줄이는 중 (${i + 1}단계)`);
    await breathe();
    const doc = i ? await read() : first;
    for (const x of [...doc.getRoot().listAnimations(), ...doc.getRoot().listCameras()]) x.dispose();
    note(doc, json);
    await doc.transform(dedup(), weld());
    await breathe();
    await doc.transform(simplify({ simplifier: MeshoptSimplifier, ratio: Math.min(1, level.tris / triangles(doc)), error: level.error }));
    await breathe();
    await shrinkTextures(doc, level);
    await doc.transform(prune({ keepLeaves: true }), meshopt({ encoder: MeshoptEncoder, level: 'medium' }));
    made = { data: await io.writeBinary(doc), tris: triangles(doc) };
    if (made.data.byteLength <= GOAL && made.tris <= BODY[0].tris * 1.02) break;
  }
  const to = { bytes: made.data.byteLength, tris: made.tris };
  const why = to.bytes <= GOAL && to.tris <= BODY[0].tris * 1.02 ? '' : '더 줄이면 모양이 망가져 여기서 멈췄습니다. 손님 화면에 늦게 뜰 수 있습니다.';
  return { blob: new Blob([made.data], { type: 'model/gltf-binary' }), from, to, why, ms: Math.round(performance.now() - began) };
}
