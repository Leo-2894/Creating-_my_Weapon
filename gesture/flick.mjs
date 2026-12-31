// 손가락을 튕기는 순간을 찾는다. 꾸미는 데만 쓴다: 기능을 실행하지 않고, 등록, 시험, 저장에 쓰지 않는다.
// 길이의 단위 "손"은 화면에 보이는 손바닥 크기다. 자리는 모두 손바닥 가운데에서 잰다. 그래서 손 전체를 휘두르는 것은 세지 않는다.

// 사용자의 손 기록에서 평소 설명 4분에 6번 나오게 맞췄다. 실제로 튕긴 기록은 없어서, 튕긴 것을 얼마나 찾는지는 모른다.
export const FLICK = Object.freeze({
  windowMs: 160, // 이 안에 일어난 움직임만 튕긴 것이다. 손을 1초에 25번쯤 찾고 빠른 손은 한 번씩 놓친다
  touch: 0.45, // 엄지와 이만큼(손) 가까웠으면 맞닿아 있었던 것이다. 겹쳐 보이는 손끝은 자리가 정확하지 않다
  apart: 0.45, // 맞닿았던 손끝이 이만큼(손) 벌어지면 튕긴 것이다
  reach: 0.75, // 맞닿지 않았으면 손끝이 이만큼(손) 바깥으로 펴져야 한다
  alone: 0.5, // 약지와 새끼손가락은 그 손가락이 간 거리의 이 비율보다 덜 움직여야 한다. 손 전체를 펴는 것과 가린다
  still: 0.18, // 그동안 손바닥의 마디는 서로 이보다(손) 덜 움직여야 한다. 손을 돌리거나 모델이 손을 잘못 본 것과 가린다
  heldMs: 80, // 튕기기 전에 손끝이 이만큼은 그 자리에 머물러 있었어야 한다. 한 화면만 튄 것과 가린다
  restMs: 700, // 한 번 나온 뒤 쉬는 시간. 두 손을 합쳐 1초에 두 번을 넘지 않는다
});

const PALM = [0, 5, 9, 13, 17];
const THUMB = 4;
const FINGERS = [8, 12]; // 검지, 가운뎃손가락
const OTHERS = [16, 20];

const dist = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);

// 손바닥 가운데에서 잰 손끝 자리(손)
function shapeOf(points, size) {
  const center = [0, 1].map((k) => PALM.reduce((sum, j) => sum + points[j][k], 0) / PALM.length);
  return (j) => points[j].map((v, k) => (v - center[k]) / size);
}

// 방금 튕긴 손끝의 번호. 없으면 null이다. 마지막 두 화면에서 모두 떨어져 있어야 하므로 한 화면 늦게 안다.
function flickOf(trail) {
  if (trail.length < 4) return null;
  const last = trail.at(-1);
  const size = Math.max(dist(last.points[0], last.points[9]), dist(last.points[5], last.points[17]));
  const [now, just] = [last, trail.at(-2)].map((p) => shapeOf(p.points, size));
  for (let i = trail.length - 3; i > 0 && last.t - trail[i].t <= FLICK.windowMs; i -= 1) {
    const old = shapeOf(trail[i].points, size);
    if (PALM.some((k) => dist(now(k), old(k)) > FLICK.still)) continue;
    const held = trail.slice(0, i).findLast((p) => trail[i].t - p.t >= FLICK.heldMs);
    if (!held || trail[i].t - held.t > FLICK.windowMs) continue;
    const before = shapeOf(held.points, size);
    for (const j of FINGERS) {
      const way = dist(now(j), old(j));
      if (OTHERS.some((k) => dist(now(k), old(k)) > way * FLICK.alone)) continue;
      if (dist(old(j), before(j)) > way / 3) continue;
      const gapOf = (shape) => dist(shape(j), shape(THUMB));
      const snapped = Math.max(gapOf(old), gapOf(before)) < FLICK.touch && way > FLICK.apart
        && Math.min(gapOf(now), gapOf(just)) - gapOf(old) > FLICK.apart;
      const outOf = (shape) => dist(shape(j), [0, 0]);
      const opened = Math.min(outOf(now), outOf(just)) - outOf(old) > FLICK.reach;
      if (snapped || opened) return j;
    }
  }
  return null;
}

// 돌려주는 함수를 화면마다 부른다. trails: overlay.mjs의 createTrails가 준 것. 튕긴 손끝의 자리 [x, y]나 null을 돌려준다.
export function createFlicks() {
  let firedAt = -Infinity;
  return function step(t, trails) {
    if (t - firedAt < FLICK.restMs) return null;
    for (const trail of trails) {
      if (trail.at(-1).t !== t) continue;
      const j = flickOf(trail);
      if (j === null) continue;
      firedAt = t;
      return trail.at(-1).points[j];
    }
    return null;
  };
}
