// 영상 위에 손가락 마디를 잇는 선과 손이 지나온 길을 그린다. 보여 주기만 한다: 알아보기, 등록, 시험, 저장에 쓰지 않는다.
// 손 좌표는 motion.mjs와 같다: 관절 21개의 [x, y], 화면 높이를 1로 본다.
import { CONFIG } from './motion.mjs';

export const TRAIL_MS = 1000; // 지나온 길을 보여 주는 시간
const KNUCKLE = 9; // 길은 가운뎃손가락 뿌리를 따라간다
const BONES = [[0, 1, 2, 3, 4], [0, 5, 6, 7, 8], [9, 10, 11, 12], [13, 14, 15, 16], [0, 17, 18, 19, 20], [5, 9, 13, 17]];

const dist = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);

// 돌려주는 함수를 화면마다 부른다. 지금 보이는 손마다 지나온 자리 [{ at: [x, y], age: 0(지금)~1(사라짐) }]를 돌려준다.
export function createTrails() {
  let trails = []; // 손마다 [{ t, at }]
  return function step(t, hands) {
    trails = trails.filter((trail) => t - trail.at(-1).t <= CONFIG.lostMs);
    // 가까운 것끼리 이어 같은 손으로 본다. 모델이 두 손을 주는 순서는 화면마다 바뀔 수 있다.
    const pairs = trails.flatMap((trail) => hands.map((points) => {
      const size = Math.max(dist(points[0], points[9]), dist(points[5], points[17]));
      return { trail, points, d: dist(trail.at(-1).at, points[KNUCKLE]) / size };
    })).filter((p) => p.d <= CONFIG.jumpMax).sort((a, b) => a.d - b.d);
    const fresh = new Set(hands);
    for (const { trail, points } of pairs) {
      if (trail.at(-1).t === t || !fresh.delete(points)) continue;
      trail.push({ t, at: points[KNUCKLE] });
    }
    for (const points of fresh) trails.push([{ t, at: points[KNUCKLE] }]);
    for (const trail of trails) while (t - trail[0].t >= TRAIL_MS) trail.shift();
    // 지금 안 보이는 손의 길은 바로 감춘다. 0.2초 안에 다시 보이면 이어진다.
    return trails.filter((trail) => trail.at(-1).t === t).map((trail) => trail.map((p) => ({ at: p.at, age: (t - p.t) / TRAIL_MS })));
  };
}

export function createOverlay(canvas) {
  const ctx = canvas.getContext('2d');
  let step = createTrails();

  function line(points, color, width) {
    ctx.beginPath();
    points.forEach(([x, y]) => ctx.lineTo(x, y));
    ctx.strokeStyle = color;
    ctx.lineWidth = width;
    ctx.stroke();
  }

  return {
    // width, height: 영상의 크기. 캔버스를 같은 크기로 맞춰야 CSS가 둘을 같은 자리에 놓는다.
    draw(t, hands, width, height) {
      if (canvas.width !== width || canvas.height !== height) Object.assign(canvas, { width, height });
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.clearRect(0, 0, width, height);
      ctx.scale(height, height);
      ctx.lineJoin = 'round';
      ctx.lineCap = 'butt'; // 옅은 선의 둥근 끝이 겹치면 점으로 보인다
      for (const trail of step(t, hands)) {
        for (let i = 1; i < trail.length; i += 1) line([trail[i - 1].at, trail[i].at], `rgb(255 142 38 / ${0.8 * (1 - trail[i].age)})`, 0.014);
      }
      ctx.lineCap = 'round';
      // 밝은 옷과 어두운 배경에서 모두 보이게 어두운 테두리를 먼저 그리고, 그 위에 넓고 옅은 빛과 밝은 선을 겹친다.
      for (const [color, w] of [['rgb(0 0 0 / .5)', 0.016], ['rgb(255 142 38 / .35)', 0.03], ['#ffe2b0', 0.006]]) {
        for (const points of hands) for (const bone of BONES) line(bone.map((j) => points[j]), color, w);
      }
    },
    clear() {
      step = createTrails();
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.clearRect(0, 0, canvas.width, canvas.height);
    },
  };
}
