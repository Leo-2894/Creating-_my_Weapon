// 음원 편집(LC-32). 재생과 WAV 저장이 같은 결과를 쓴다. 서버가 이 파일을 페이지에 넣어 보낸다.
// 순서: 구간 → 속도(높낮이 유지) → 크기 → 잡음. 같은 입력과 설정이면 결과가 항상 같다.

// 속도: 짧은 조각을 겹쳐 잇는다(WSOLA). 조각마다 원본의 '출력 위치 × 속도'에서 ±10ms 안의 가장 매끄러운 곳을 고르므로
// 원본 시각과의 차이가 뒤로 가도 쌓이지 않는다.
function stretch(x, speed, sr) {
  if (speed === 1) return x;
  const hop = Math.round(sr * 0.02), size = hop * 2, seek = Math.round(sr * 0.01);
  const n = Math.round(x.length / speed), out = new Float32Array(n);
  const win = Float32Array.from({ length: size }, (_, i) => 0.5 - 0.5 * Math.cos(2 * Math.PI * i / size));
  const at = i => (i >= 0 && i < x.length ? x[i] : 0);
  let prev = -hop;
  for (let k = -1; k * hop < n; k++) {
    const base = Math.round(k * hop * speed), want = prev + hop;
    let best = base, top = -Infinity;
    for (let d = -seek; d <= seek; d += 2) {
      let dot = 0, energy = 1e-9;
      for (let i = 0; i < hop; i += 2) { const v = at(base + d + i); dot += v * at(want + i); energy += v * v; }
      const score = dot / Math.sqrt(energy) - Math.abs(d) * 1e-9;  // 같으면 원래 위치에 가까운 쪽
      if (score > top) { top = score; best = base + d; }
    }
    for (let i = 0; i < size; i++) { const o = k * hop + i; if (o >= 0 && o < n) out[o] += at(best + i) * win[i]; }
    prev = best;
  }
  return out;
}

// x: 단일 채널 Float32Array 전체 파일. e: 서버가 검사한 설정. 반환: 16비트 소리
function renderEdit(x, sr, e) {
  const total = x.length / sr;
  if (e.start >= total) throw new Error(`시작이 음성 길이(${total.toFixed(1)}초)보다 뒤입니다`);
  if (e.end !== null && e.end > total + 0.05) throw new Error(`끝이 음성 길이(${total.toFixed(1)}초)보다 뒤입니다`);
  const y = stretch(x.subarray(Math.round(e.start * sr), e.end === null ? x.length : Math.round(e.end * sr)), e.speed, sr);
  const out = new Int16Array(y.length);
  let seed = 19;  // 고정: 같은 설정이면 잡음도 같다
  for (let i = 0; i < y.length; i++) {
    let v = y[i] * e.volume;
    if (e.noise) {
      seed = (seed + 0x6D2B79F5) | 0;  // mulberry32
      let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      v += (((t ^ (t >>> 14)) >>> 0) / 2147483648 - 1) * e.noise / 100;
    }
    out[i] = Math.max(-1, Math.min(1, v)) * 32767;
  }
  return out;
}

function wavBytes(pcm, sr) {
  const buf = new ArrayBuffer(44 + pcm.length * 2), v = new DataView(buf);
  const w = (o, s) => [...s].forEach((c, i) => v.setUint8(o + i, c.charCodeAt(0)));
  w(0, "RIFF"); v.setUint32(4, 36 + pcm.length * 2, true); w(8, "WAVEfmt "); v.setUint32(16, 16, true);
  v.setUint16(20, 1, true); v.setUint16(22, 1, true); v.setUint32(24, sr, true); v.setUint32(28, sr * 2, true);
  v.setUint16(32, 2, true); v.setUint16(34, 16, true); w(36, "data"); v.setUint32(40, pcm.length * 2, true);
  for (let i = 0; i < pcm.length; i++) v.setInt16(44 + i * 2, pcm[i], true);
  return buf;
}

if (typeof module !== "undefined") module.exports = { stretch, renderEdit, wavBytes };  // node 시험용
