// 얼굴 사진에서 눈과 입의 자리를 다시 맞춘다. 모델이 알려 준 자리는 한쪽으로 함께 밀려 있을 수 있어, 그 둘레에서 실제로 그려진 눈과 입 선을 찾는다. 화면을 모른다.
const FAR = [0.14, 0.07]; // 세 자리가 함께 밀린 정도의 한계(사진의 비율: 가로, 세로)
const NEAR = 0.035; // 하나씩 더 맞추는 거리
const N = 256;
const range = (most, step) => { const out = []; for (let v = -Math.floor(most / step) * step; v <= most + 1e-9; v += step) out.push(v); return out; };
const middle = (list) => list.sort((a, b) => a - b)[list.length >> 1];

// image: { data, width, height }(RGBA), face: { mouth, left, right }. 각각 { x, y, width, height }는 사진의 비율. 찾지 못한 자리는 받은 그대로 둔다
export function snap(image, face) {
  const { mouth, left, right } = face;
  if (!left || !right) return face;
  const px = new Float32Array(N * N * 3);
  for (let y = 0; y < N; y += 1) for (let x = 0; x < N; x += 1) {
    const [x0, x1, y0, y1] = [Math.floor((x * image.width) / N), Math.max(1, Math.floor(image.width / N)), Math.floor((y * image.height) / N), Math.max(1, Math.floor(image.height / N))];
    for (let j = 0; j < y1; j += 1) for (let i = 0; i < x1; i += 1) for (let c = 0; c < 3; c += 1) px[(y * N + x) * 3 + c] += image.data[((y0 + j) * image.width + x0 + i) * 4 + c] / (x1 * y1);
  }
  const eyes = { x: (left.x + right.x) / 2, y: (left.y + right.y) / 2 };
  // 살색: 두 눈 사이부터 코까지의 색. 수염이나 앞머리가 끼지 않는 곳이다
  const skin = [0, 1, 2].map((c) => {
    const out = [];
    for (let y = eyes.y + 0.1 * (mouth.y - eyes.y); y < eyes.y + 0.6 * (mouth.y - eyes.y); y += 1 / N) for (let x = eyes.x - 0.1; x < eyes.x + 0.1; x += 1 / N) out.push(px[(Math.floor(y * N) * N + Math.floor(x * N)) * 3 + c]);
    return middle(out);
  });
  const get = (list, x, y) => (x < 0 || y < 0 || x >= N || y >= N ? 0 : list[Math.floor(y) * N + Math.floor(x)]);
  const odd = new Float32Array(N * N); // 살색과 다른 정도
  const line = new Float32Array(N * N); // 바로 위아래와 다른 정도. 위아래가 모두 비슷한 색일 때만 선이다
  for (let y = 0; y < N; y += 1) for (let x = 0; x < N; x += 1) {
    const i = y * N + x;
    odd[i] = Math.min(1, Math.hypot(...skin.map((v, c) => px[i * 3 + c] - v)) / 90);
    if (y < 5 || y >= N - 5) continue;
    const [up, down] = [i - 5 * N, i + 5 * N];
    const [dark, gap] = [0, 1, 2].reduce(([a, b], c) => [a + (px[up * 3 + c] + px[down * 3 + c]) / 2 - px[i * 3 + c], b + Math.abs(px[up * 3 + c] - px[down * 3 + c])], [0, 0]);
    line[i] = Math.min(60, Math.max(0, dark - 0.7 * gap)) / 60;
  }
  const mean = (list, x, y, w, h, keep = () => true) => {
    let [sum, count] = [0, 0];
    for (let v = -1; v <= 1; v += 0.25) for (let u = -1; u <= 1; u += 0.25) if (keep(u, v)) { sum += get(list, (x + (u * w) / 2) * N, (y + (v * h) / 2) * N); count += 1; }
    return sum / count;
  };
  // 눈: 안은 살색과 다르고 아래와 양옆은 살색이다. 위는 앞머리가 덮을 수 있어 적게 본다
  const eye = (e, x, y) => mean(odd, x, y, e.width * 0.8, e.height * 0.8, (u, v) => u * u + v * v <= 1)
    - (mean(odd, x, y + e.height * 0.7, e.width * 0.8, e.height * 0.3) + mean(odd, x - e.width * 0.75, y + e.height * 0.3, e.width * 0.2, e.height * 0.6) + mean(odd, x + e.width * 0.75, y + e.height * 0.3, e.width * 0.2, e.height * 0.6) + 0.5 * mean(odd, x, y - e.height * 0.85, e.width, e.height * 0.3)) / 3.5;
  const lips = (x, y) => {
    let sum = 0;
    for (let u = -0.5; u <= 0.5; u += 0.05) sum += Math.min(0.35, Math.max(...[-1, 0, 1].map((d) => get(line, (x + u * mouth.width) * N, y * N + d)))) / 0.35; // 짙기보다 끝까지 이어지는지를 본다. 코의 그늘은 짧다
    return sum / 21;
  };
  const best = (xs, ys, score, far = 0.6) => { let got = { x: 0, y: 0, v: -Infinity }; for (const y of ys) for (const x of xs) { const v = score(x, y) - far * Math.hypot(x, y); if (v > got.v) got = { x, y, v }; } return got; };
  const all = best(range(FAR[0], 0.01), range(FAR[1], 0.01), (x, y) => eye(left, left.x + x, left.y + y) + eye(right, right.x + x, right.y + y) + 0.7 * lips(mouth.x + x, mouth.y + y));
  const near = (p, by, score, most) => { const s = best(range(most, 0.005), range(most, 0.005), (x, y) => score(p.x + by.x + x, p.y + by.y + y, y), 2); return { ...p, x: p.x + by.x + s.x, y: p.y + by.y + s.y }; };
  const [a, b] = [left, right].map((e) => near(e, all, (x, y) => eye(e, x, y), NEAR));
  if (Math.min(eye(a, a.x, a.y), eye(b, b.x, b.y)) < 0.15) return face; // 눈이 그려져 있지 않거나 가려졌다
  const by = { x: (a.x + b.x) / 2 - eyes.x, y: (a.y + b.y) / 2 - eyes.y }; // 입은 눈이 밀린 만큼 옮기고, 가까이에 입 선이 있을 때만 다듬는다
  const m = near(mouth, by, (x, y, up) => lips(x, y) - 10 * Math.max(0, -up), 0.025); // 위쪽에는 코의 그늘이 있어 덜 옮긴다
  if (lips(m.x, m.y) < 0.6) return { mouth: { ...mouth, x: mouth.x + by.x, y: mouth.y + by.y }, left: a, right: b }; // 입 선이 없다. 코의 그늘은 입보다 짧다
  // 입 선을 따라가며 양 끝과 기울기를 잰다
  const seen = [];
  for (let x = Math.ceil((m.x - mouth.width) * N); x <= (m.x + mouth.width) * N; x += 1) {
    let top = { v: 0 };
    for (let d = -4; d <= 4; d += 1) { const v = get(line, x, m.y * N + d); if (v > top.v) top = { x: (x + 0.5) / N, y: Math.floor(m.y * N + d + 0.5) / N, v }; }
    if (top.v > 0.12) seen.push(top);
  }
  const run = [];
  for (const p of seen.filter((p) => p.x >= m.x)) if (p.x - (run.at(-1)?.x ?? m.x) < 0.025) run.push(p);
  for (const p of seen.filter((p) => p.x < m.x).reverse()) if ((run[0]?.x ?? m.x) - p.x < 0.025) run.unshift(p);
  if (run.length < 6) return { mouth: m, left: a, right: b };
  const [x, y, width] = [(run[0].x + run.at(-1).x) / 2, middle(run.map((p) => p.y)), run.at(-1).x - run[0].x];
  const cx = run.reduce((s, p) => s + p.x, 0) / run.length;
  const slope = run.reduce((s, p) => s + (p.x - cx) * (p.y - y), 0) / run.reduce((s, p) => s + (p.x - cx) ** 2, 0);
  const roll = (Math.atan2(b.y - a.y, b.x - a.x) + Math.atan(slope)) / 2; // 두 눈의 기울기와 입 선의 기울기
  return { mouth: { ...m, x, y, width: Math.min(1.6 * mouth.width, Math.max(0.6 * mouth.width, width)), roll: Math.min(0.35, Math.max(-0.35, roll)) }, left: a, right: b };
}
