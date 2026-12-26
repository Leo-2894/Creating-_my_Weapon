// 손동작 판단 규칙. 카메라와 화면을 모른다: 시각(ms)과 그때 보인 손 모양만 받는다.

// 여기 한 곳에서만 정한다. 화면과 결과 표가 이 값을 그대로 보여 준다.
export const CONFIG = Object.freeze({
  holdMs: 700, // 이만큼 끊기지 않고 유지하면 실행한다
  minScore: 0.6, // 모델이 준 점수가 이보다 낮은 손 모양은 명령으로 세지 않는다
  releaseMs: 500, // 명령 모양이 이만큼 계속 안 보여야 손을 푼 것이다
  maxGapMs: 300, // 프레임 사이가 이보다 벌어지면 그동안은 보지 못한 것이다
});

// commands: 명령으로 쓸 손 모양 이름들. 돌려주는 함수를 프레임마다 부른다.
// hands: [{ name, score }] — 그 프레임에 보인 손(두 손까지)
export function createHold(commands, cfg = CONFIG) {
  let shape = null; // 지금 유지 중인 명령 모양
  let since = 0;
  let latched = false; // 실행한 뒤 아직 손을 풀지 않았다
  let clearSince = null;
  let last = -Infinity;

  return function step(t, hands) {
    if (t - last > cfg.maxGapMs) { shape = null; clearSince = null; }
    last = t;
    const seen = hands.filter((h) => commands.includes(h.name));

    if (latched) {
      // 점수가 낮아도 명령 모양이 보이면 아직 들고 있는 것이다. 다시 실행되는 쪽이 더 나쁘다.
      if (seen.length) clearSince = null;
      else {
        clearSince ??= t;
        if (t - clearSince >= cfg.releaseMs) latched = false;
      }
      return { fired: null, shape: null, progress: 0, latched };
    }

    const clear = new Set(seen.filter((h) => h.score >= cfg.minScore).map((h) => h.name));
    const now = clear.size === 1 ? [...clear][0] : null; // 두 손이 서로 다른 명령이면 없는 것으로 본다
    if (now !== shape) { shape = now; since = t; }
    const progress = shape ? Math.min(1, (t - since) / cfg.holdMs) : 0;
    if (progress < 1) return { fired: null, shape, progress, latched };

    const fired = shape;
    shape = null;
    latched = true;
    clearSince = null;
    return { fired, shape: fired, progress, latched };
  };
}
