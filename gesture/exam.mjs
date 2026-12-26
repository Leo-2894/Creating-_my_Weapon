// "시험 시작"의 순서와 세는 법. 카메라와 화면을 모른다: 시각, 보인 손 모양, 판단 규칙의 결과만 받는다.
import { CONFIG, createHold } from './rules.mjs';

export const COMMANDS = { Victory: '브이', Closed_Fist: '주먹' };
export const SHAPES = {
  Closed_Fist: '주먹', Open_Palm: '편 손바닥', Pointing_Up: '검지 위로', Thumb_Down: '엄지 아래로',
  Thumb_Up: '엄지 위로', Victory: '브이', ILoveYou: '엄지·검지·새끼 펴기',
};

export const PLAN = Object.freeze({
  tries: 10, // 구간마다 손짓별 횟수
  restMs: 2000, // 안내 사이에 손을 푸는 시간
  restMaxMs: 5000, // 상품을 쥔 손이 계속 명령으로 보여도 여기까지만 기다리고 다음 안내로 간다
  windowMs: 5000, // 안내가 나온 뒤 이 안에 실행되면 성공
  talkMs: 300000, // 평소처럼 설명하는 시간
});

const median = (values) => {
  const s = [...values].sort((a, b) => a - b);
  return s.length ? (s[(s.length - 1) >> 1] + s[s.length >> 1]) / 2 : null;
};

export function createExam(plan = PLAN) {
  const names = Object.keys(COMMANDS);
  const sections = ['빈손', '상품을 든 손'].map((name) => ({
    name,
    trials: Array.from({ length: plan.tries * names.length }, (_, i) => ({ target: names[i % names.length] })),
  }));
  const talk = {
    ms: 0,
    fires: Object.fromEntries(names.map((n) => [n, 0])),
    shapes: Object.fromEntries(Object.keys(SHAPES).map((n) => [n, 0])),
  };
  const alone = Object.keys(SHAPES).map((n) => createHold([n])); // 모양마다 그것만 명령인 규칙

  let phase = 'ready'; // ready → (rest → go)×횟수 → 다음 구간의 ready → … → rest → talk → done
  let s = 0; // 2이면 설명 구간
  let i = 0;
  let elapsed = 0; // 이 단계에서 실제로 본 시간
  let last = null;
  let firstSeen = null;

  const go = (next) => { phase = next; elapsed = 0; firstSeen = null; };
  const trial = () => sections[s]?.trials[i];

  function finishTrial(result) {
    Object.assign(trial(), { tried: true, ...result });
    i += 1;
    if (trial()) return go('rest');
    s += 1;
    i = 0;
    go('ready');
  }

  return {
    ready() { if (phase === 'ready') go('rest'); },

    view() {
      const limit = { rest: plan.restMs, go: plan.windowMs, talk: plan.talkMs }[phase] ?? 0;
      return {
        phase,
        section: sections[s]?.name ?? '평소처럼 설명',
        target: trial()?.target ?? null,
        index: i,
        total: sections[s]?.trials.length ?? 0,
        leftMs: Math.max(0, limit - elapsed),
      };
    },

    step(t, hands, { fired, shape, latched }) {
      // 화면이 멈춰 보지 못한 시간은 시험한 시간으로 세지 않는다.
      const dt = last === null ? 0 : Math.min(t - last, CONFIG.maxGapMs);
      last = t;
      if (phase === 'ready' || phase === 'done') return;
      elapsed += dt;

      if (phase === 'rest') {
        if (fired && trial()) trial().early = (trial().early ?? 0) + 1;
        const relaxed = !latched && !shape;
        if (elapsed >= plan.restMaxMs || (elapsed >= plan.restMs && relaxed)) go(trial() ? 'go' : 'talk');
        return;
      }

      if (phase === 'go') {
        const { target } = trial();
        if (hands.some((h) => h.name === target && h.score >= CONFIG.minScore)) firstSeen ??= t;
        if (fired === target) return finishTrial({ ms: t - firstSeen });
        if (fired) trial().wrong = (trial().wrong ?? 0) + 1;
        if (elapsed >= plan.windowMs) finishTrial({});
        return;
      }

      talk.ms = Math.min(elapsed, plan.talkMs);
      if (fired) talk.fires[fired] += 1;
      for (const hold of alone) {
        const own = hold(t, hands).fired;
        if (own) talk.shapes[own] += 1;
      }
      if (elapsed >= plan.talkMs) go('done');
    },

    report() {
      const sum = (list, key) => list.reduce((n, x) => n + (x[key] ?? 0), 0);
      const times = (list) => list.map((x) => x.ms).filter((ms) => ms !== undefined);
      return {
        finished: phase === 'done',
        rows: sections.flatMap(({ name, trials }) => names.map((target) => {
          const mine = trials.filter((x) => x.target === target);
          return {
            section: name,
            target,
            tries: mine.filter((x) => x.tried).length,
            ok: times(mine).length,
            wrong: sum(mine, 'wrong'),
            early: sum(mine, 'early'),
            medianMs: median(times(mine)),
          };
        })),
        medianMs: median(times(sections.flatMap((x) => x.trials))),
        talk: structuredClone(talk),
      };
    },
  };
}

const sec = (ms, digits = 2) => (ms === null ? '-' : `${(ms / 1000).toFixed(digits)}초`);

// 화면의 표와 복사할 글이 같은 내용을 쓴다.
export function reportTables(r) {
  return [
    { title: `조건 (${r.finished ? '끝까지 함' : '끝까지 하지 않음'})`, head: ['유지 시간', '점수 기준', '손을 푼 것으로 보는 시간'],
      rows: [[sec(CONFIG.holdMs, 1), String(CONFIG.minScore), sec(CONFIG.releaseMs, 1)]] },
    { title: '손짓', head: ['구간', '손짓', '성공', '다른 명령 실행', '안내 전 실행', '걸린 시간(가운데 값)'],
      rows: [
        ...r.rows.map((x) => [x.section, COMMANDS[x.target], `${x.ok}/${x.tries}`, `${x.wrong}번`, `${x.early}번`, sec(x.medianMs)]),
        ['전체', '-', `${r.rows.reduce((n, x) => n + x.ok, 0)}/${r.rows.reduce((n, x) => n + x.tries, 0)}`, '-', '-', sec(r.medianMs)],
      ] },
    { title: '평소처럼 설명할 때 잘못 실행된 수', head: ['설명한 시간', '상품이 바뀜(브이)', '채팅이 접힘·펴짐(주먹)'],
      rows: [[sec(r.talk.ms, 0), `${r.talk.fires.Victory}번`, `${r.talk.fires.Closed_Fist}번`]] },
    { title: '같은 시간에 그 모양 하나만 명령으로 썼다면 잘못 실행됐을 수', head: ['손 모양', '모델 이름', '수'],
      rows: Object.entries(SHAPES).map(([name, label]) => [label, name, `${r.talk.shapes[name]}번`]) },
  ];
}

export function reportText(r) {
  const line = (cells) => `| ${cells.join(' | ')} |`;
  return reportTables(r)
    .map(({ title, head, rows }) => [`### ${title}`, '', line(head), line(head.map(() => '---')), ...rows.map(line)].join('\n'))
    .join('\n\n');
}
