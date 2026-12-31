// 그림을 방송용으로 줄인다: 투명한 가장자리를 자르고, 긴 변을 맞추고, WebP로 바꾼다. 브라우저 안에서만 한다.
export const SIDES = { character: 1024, photo: 1280, stage: 1920 };

// 투명하지 않은 부분의 네모 { x, y, w, h }. 모두 투명하면 null
export function opaqueBox(data, width, height, min = 8) {
  let [x0, y0, x1, y1] = [width, height, -1, -1];
  for (let y = 0, i = 3; y < height; y += 1) {
    for (let x = 0; x < width; x += 1, i += 4) {
      if (data[i] <= min) continue;
      if (x < x0) x0 = x;
      if (x > x1) x1 = x;
      if (y < y0) y0 = y;
      y1 = y;
    }
  }
  return x1 < 0 ? null : { x: x0, y: y0, w: x1 - x0 + 1, h: y1 - y0 + 1 };
}

// 상품이 바닥에 닿은 높이: 그림의 아래 끝에서 위로 얼마인가(0~1). 앞에 놓인 숟가락 같은 작은 물건이 아니라 가장 넓은 부분의 아래 끝을 본다
export function floorOf(data, width, height) {
  const ends = [];
  for (let x = 0; x < width; x += 1) {
    let y = height - 1;
    while (y >= 0 && data[4 * (y * width + x) + 3] < 128) y -= 1;
    if (y >= 0) ends.push(y);
  }
  ends.sort((a, b) => a - b);
  const lift = ends.length ? 1 - (ends[Math.floor(ends.length * 0.6)] + 1) / height : 0;
  return lift > 0.3 ? 0 : lift; // 매달린 모양이면 알 수 없다
}

export async function shrinkImage(file, kind) {
  const began = performance.now();
  const bitmap = await createImageBitmap(file).catch(() => { throw new Error('그림을 읽지 못했습니다. PNG, WebP, JPG인지 확인하세요.'); });
  const from = { width: bitmap.width, height: bitmap.height, bytes: file.size };
  let box = { x: 0, y: 0, w: bitmap.width, h: bitmap.height };
  if (kind !== 'stage') { // 상품도 빈 아래쪽이 있으면 바닥에서 떠 보인다
    // 큰 그림은 작게 그려 가장자리를 찾는다.
    const k = Math.min(1, 1024 / Math.max(bitmap.width, bitmap.height));
    const small = new OffscreenCanvas(Math.max(1, Math.round(bitmap.width * k)), Math.max(1, Math.round(bitmap.height * k)));
    const g = small.getContext('2d', { willReadFrequently: true });
    g.drawImage(bitmap, 0, 0, small.width, small.height);
    const b = opaqueBox(g.getImageData(0, 0, small.width, small.height).data, small.width, small.height);
    if (!b) throw new Error('그림이 모두 투명합니다.');
    const [x, y] = [Math.max(0, Math.floor((b.x - 1) / k)), Math.max(0, Math.floor((b.y - 1) / k))];
    box = { x, y, w: Math.min(bitmap.width - x, Math.ceil((b.w + 2) / k)), h: Math.min(bitmap.height - y, Math.ceil((b.h + 2) / k)) };
  }
  const k = Math.min(1, SIDES[kind] / Math.max(box.w, box.h));
  const out = new OffscreenCanvas(Math.max(1, Math.round(box.w * k)), Math.max(1, Math.round(box.h * k)));
  const g = out.getContext('2d');
  g.imageSmoothingQuality = 'high';
  g.drawImage(bitmap, box.x, box.y, box.w, box.h, 0, 0, out.width, out.height);
  bitmap.close();
  const blob = await out.convertToBlob({ type: 'image/webp', quality: 0.85 });
  if (blob.type !== 'image/webp') throw new Error('이 브라우저는 WebP로 바꾸지 못합니다.');
  return { blob, from, to: { width: out.width, height: out.height, bytes: blob.size }, ms: Math.round(performance.now() - began) };
}
