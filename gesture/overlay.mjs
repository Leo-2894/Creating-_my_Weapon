// 손마다 지나온 길을 잇는다. 보여 주는 데만 쓴다: 알아보기, 등록, 시험, 저장에 쓰지 않는다. 그리는 것은 orb.mjs가 한다.
// 손 하나 = 관절 21개의 [x, y]. 손 크기에 견주어 재므로 길이의 단위는 무엇이든 된다.
import { CONFIG } from './motion.mjs';

export const TRAIL_MS = 1000; // 지나온 길을 보여 주는 시간
const KNUCKLE = 9; // 길은 가운뎃손가락 뿌리를 따라간다

const dist = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);

// 돌려주는 함수를 화면마다 부른다. 지금 보이는 손마다 지나온 자리 [{ t, at: [x, y], points, age: 0(지금)~1(사라짐) }]를 돌려준다.
// keepLost: 방금 놓친 손의 길도 이어질 수 있는 동안(0.2초)은 돌려준다
export function createTrails(keepLost = false) {
  let trails = []; // 손마다 [{ t, at, points }]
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
      trail.push({ t, at: points[KNUCKLE], points });
    }
    for (const points of fresh) trails.push([{ t, at: points[KNUCKLE], points }]);
    for (const trail of trails) while (trail.length > 1 && t - trail[0].t >= TRAIL_MS) trail.shift();
    // 지금 안 보이는 손의 길은 바로 감춘다. 0.2초 안에 다시 보이면 이어진다.
    return trails.filter((trail) => keepLost || trail.at(-1).t === t).map((trail) => trail.map((p) => ({ ...p, age: (t - p.t) / TRAIL_MS })));
  };
}
