// 기능의 실행 효과를 보여 준다. 판과 이름은 여기서 움직이고, 구체와 빛은 orb.mjs가 다른 스레드에서 그린다. 보여 주기만 한다: 알아보기, 등록, 시험, 저장에 쓰지 않는다.
// 손 좌표는 motion.mjs와 같다: 관절 21개의 [x, y], 화면 높이를 1로 본다. 자리를 나타내는 다른 값은 무대 왼쪽 위에서 잰 픽셀이다.
import { difference, piecesOf } from './motion.mjs';

export const EFFECT_MS = 1400; // 실행 효과의 길이. 방송 종료의 확인 창과 작아진 구체는 답할 때까지 남는다
const CALM_MS = 1000; // 효과가 시작되고 이 안에 또 실행하면 이름만 바꾼다. 버튼을 연달아 눌러도 깜빡이지 않는다
const TIPS = [4, 8, 12, 16, 20];
const KNUCKLE = 9;

const dist = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);

// 손 좌표를 화면에 보이는 자리로 바꾼다. 영상은 좌우가 뒤집혀 보이고, box 안에 비율대로 꽉 차게 놓인다. wide: 영상의 가로/세로
export function toScreen([x, y], wide, box) {
  const scale = Math.min(box.width / wide, box.height);
  return [box.left + box.width / 2 + (wide / 2 - x) * scale, box.top + box.height / 2 + (y - 0.5) * scale];
}

// 방금 실행된 모션을 한 손의 지금 관절과, from부터 지금까지 가장 멀리 간 방향. 되돌아오는 모션도 간 쪽이 방향이다. 제자리 모션이면 dir은 null이다.
// tracks: motion.mjs의 createTracker가 준 것, samples: 실행된 기능에 등록한 세 번
export function whoMoved(tracks, now, from, samples) {
  const seen = tracks.filter((frames) => frames.at(-1).t === now && frames[0].t <= from);
  if (!seen.length) return null;
  // 두 손이 보이면 등록한 것과 더 가까운 손이다.
  const far = (frames) => {
    const mine = piecesOf(frames, { from, to: now })[0]?.sample;
    return mine ? Math.min(...samples.map((sample) => difference(mine, sample))) : Infinity;
  };
  const frames = seen.length === 1 ? seen[0] : seen.map((f) => ({ f, d: far(f) })).sort((a, b) => a.d - b.d)[0].f;
  const path = frames.slice(frames.findLastIndex((f) => f.t <= from));
  const [start, last] = [path[0].center, path.at(-1)];
  const end = path.map((f) => f.center).reduce((a, b) => (dist(start, b) > dist(start, a) ? b : a));
  const way = dist(start, end);
  return { points: last.points, dir: way < last.size / 2 ? null : [(end[0] - start[0]) / way, (end[1] - start[1]) / way] };
}

// stage: 카메라와 판이 놓인 무대, view: 영상이 놓인 상자, title: 기능 이름을 크게 보여 줄 곳, product·chat: 상품 판과 채팅 판, dialog: 방송 종료 확인 창
export function createHologram({ stage, canvas, view, title, product, chat, dialog }) {
  const calm = matchMedia('(prefers-reduced-motion: reduce)'); // 컴퓨터의 "움직임 줄이기"
  // 손 찾기와 같은 스레드에서 그리면 1초당 손을 찾는 횟수가 8%쯤 준다.
  const orb = new Worker(new URL('./orb.mjs', import.meta.url), { type: 'module' });
  const surface = canvas.transferControlToOffscreen();
  orb.postMessage({ surface, calm: calm.matches }, [surface]);
  let width = 0;
  let height = 0;
  let lit = null; // 등록 중이면 켜진 고리의 수
  let playedAt = -Infinity;
  let timer = 0;
  let moving = []; // 움직이고 있는 판

  const middle = () => [width / 2, height * 0.44];
  // 무대 안에서의 자리와 크기
  const boxOf = (el) => {
    const [a, b] = [el.getBoundingClientRect(), stage.getBoundingClientRect()];
    return { left: a.left - b.left, top: a.top - b.top, width: a.width, height: a.height };
  };
  const centerOf = (el) => {
    const b = boxOf(el);
    return [b.left + b.width / 2, b.top + b.height / 2];
  };

  // ---- 판 ----

  // 판을 그 자리에 베껴 둔다. 진짜 판은 바로 바뀌고, 베낀 것이 날아가거나 빨려 들어간다.
  function copy(panel) {
    const ghost = panel.cloneNode(true);
    for (const el of [ghost, ...ghost.querySelectorAll('[id]')]) el.removeAttribute('id');
    ghost.setAttribute('aria-hidden', 'true');
    ghost.classList.add('ghost');
    return ghost;
  }

  // ghost: 끝나거나 멈췄을 때 치울 베낀 판
  function animate(el, frames, delay, duration, ghost = null) {
    const animation = el.animate(frames, { delay, duration, easing: 'cubic-bezier(.2, .7, .3, 1)', fill: 'both' });
    const item = { stop() { animation.cancel(); ghost?.remove(); moving = moving.filter((m) => m !== item); } };
    animation.onfinish = item.stop;
    moving.push(item);
  }

  const gone = ([x, y], scale) => ({ translate: `${x}px ${y}px`, scale, opacity: 0 });
  const here = { translate: '0px 0px', scale: 1, opacity: 1 };
  const toOrb = (panel) => {
    const [c, p] = [middle(), centerOf(panel)];
    return gone([c[0] - p[0], c[1] - p[1]], 0.05);
  };

  const EFFECTS = {
    // 상품 판이 손이 움직인 방향으로 날아가고, 구체에서 새 상품 판이 나온다.
    next(change, dir) {
      const ghost = copy(product);
      const target = centerOf(product);
      change();
      stage.append(ghost);
      animate(ghost, [here, { ...gone(dir.map((v) => v * width * 0.22), 0.9), opacity: 0.9 }, gone(dir.map((v) => v * width * 0.45), 0.7)], 120, 560, ghost);
      animate(product, [toOrb(product), here], 380, 520);
      return target;
    },
    // 채팅 판이 구체로 빨려 들어가고, 다시 보일 때는 구체에서 펼쳐져 나온다.
    chat(change) {
      const ghost = chat.hidden ? null : copy(chat);
      const target = ghost && centerOf(chat);
      const away = ghost && toOrb(chat);
      change();
      if (!ghost) {
        animate(chat, [toOrb(chat), here], 200, 550);
        return middle();
      }
      stage.append(ghost);
      animate(ghost, [here, away], 180, 550, ghost);
      return target;
    },
    // 구체가 줄어들며 빨간 확인 판이 펼쳐진다. 판은 page.mjs가 버튼으로 닫는다.
    end(change) {
      change();
      orb.postMessage({ ending: dialog.open });
      placeDialog();
      animate(dialog, [{ scale: '0 .04', opacity: 0 }, { scale: '1 .04', opacity: 1, offset: 0.5 }, { scale: '1 1', opacity: 1 }], 80, 320);
      return middle();
    },
  };

  // 확인 창을 작아진 구체 바로 아래로 옮긴다. 거기가 화면 밖이면 화면 안에서 가장 가까운 곳이다.
  function placeDialog() {
    const [box, frame, [x, y]] = [dialog.getBoundingClientRect(), stage.getBoundingClientRect(), middle()];
    const within = (v, room) => Math.max(-room, Math.min(room, v));
    const dx = within(frame.left + x - innerWidth / 2, Math.max(0, (innerWidth - box.width) / 2 - 8));
    const dy = within(frame.top + y + height * 0.12 + box.height / 2 - innerHeight / 2, Math.max(0, (innerHeight - box.height) / 2 - 8));
    dialog.style.translate = `${dx}px ${dy}px`;
  }

  dialog.addEventListener('close', () => {
    orb.postMessage({ ending: false });
    dialog.style.translate = '';
  });

  function hideTitle() {
    clearTimeout(timer);
    title.hidden = true;
    title.getAnimations().forEach((a) => a.cancel());
  }

  // 하던 효과를 바로 끝낸다. 판은 모두 제자리에 있게 된다.
  function stop() {
    for (const item of [...moving]) item.stop();
    orb.postMessage({ light: null });
    hideTitle();
  }

  // 기능을 실행하며 효과를 보여 준다. change: 기능을 실행하는 함수, name: 실행한 뒤의 이름, hand: 모션을 한 손(whoMoved), 버튼이면 null
  function play(id, change, name, hand, wide) {
    const now = performance.now();
    const again = now - playedAt < CALM_MS;
    stop();
    if (calm.matches || again) {
      change();
      if (id === 'end') {
        orb.postMessage({ ending: dialog.open });
        placeDialog();
      }
    } else {
      playedAt = now;
      const from = hand ? toScreen(hand.points[KNUCKLE], wide, boxOf(view)) : [width / 2, height * 0.95];
      const dir = hand?.dir ? [-hand.dir[0], hand.dir[1]] : [-1, 0]; // 영상처럼 좌우를 뒤집는다
      orb.postMessage({ light: { from, to: EFFECTS[id](change, dir) } });
    }
    title.textContent = name();
    title.hidden = false;
    if (!calm.matches && !again) title.animate({ opacity: [0, 1, 1, 0], offset: [0, 0.12, 0.8, 1] }, EFFECT_MS);
    timer = setTimeout(hideTitle, EFFECT_MS);
  }

  // 보이는 손의 손끝을 알린다. 움직인 만큼 빛 조각이 나온다. 화면마다 부른다.
  function follow(hands, wide) {
    if (calm.matches) return;
    const box = boxOf(view);
    orb.postMessage({ tips: hands.map((points) => TIPS.map((j) => toScreen(points[j], wide, box))) });
  }

  new ResizeObserver(() => {
    ({ clientWidth: width, clientHeight: height } = stage);
    orb.postMessage({ size: { width, height, ratio: Math.min(devicePixelRatio, 2), center: middle() } });
  }).observe(stage);
  calm.addEventListener('change', () => {
    stop();
    orb.postMessage({ calm: calm.matches });
  });

  return {
    play,
    stop,
    follow,
    // 등록 중이면 성공한 수만큼 고리를 켠다. null이면 평소 모양이다.
    rings(count) {
      if (lit === count) return;
      lit = count;
      orb.postMessage({ lit });
    },
  };
}
