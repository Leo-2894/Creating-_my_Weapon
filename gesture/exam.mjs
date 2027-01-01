// "시험 시작"의 순서와 세는 법. 카메라와 화면을 모른다: 시각과 모션을 알아본 결과만 받는다.
import { ACTIONS, CONFIG, labelOf } from './motion.mjs';

export const PLAN = Object.freeze({
  tries: 10, // 모션별 횟수
  okMin: 8, // 모션마다 이만큼 성공해야 한다
  restMs: 2000, // 안내 사이에 손을 멈추는 시간
  restMaxMs: 5000, // 상품을 쥔 손이 계속 움직여도 여기까지만 기다리고 다음 안내로 간다
  windowMs: 6000, // 안내가 나온 뒤 이 안에 알아보면 성공
  talkMs: 300000, // 평소처럼 설명하는 시간
  targets: ACTIONS.map(({ id }) => id), // 차례로 안내할 모션
  grouped: false, // true면 번갈아 하지 않고 한 모션을 다 한 뒤 다음 모션으로 가고, 그 사이에 준비를 기다린다
});

const median = (values) => {
  const s = [...values].sort((a, b) => a - b);
  return s.length ? (s[(s.length - 1) >> 1] + s[s.length >> 1]) / 2 : null;
};

const sum = (list, key) => list.reduce((n, x) => n + (x[key] ?? 0), 0);

export function createExam(plan = PLAN) {
  const trials = Array.from({ length: plan.tries * plan.targets.length }, (_, n) => ({
    target: plan.targets[plan.grouped ? Math.floor(n / plan.tries) : n % plan.targets.length],
  }));
  const talk = { ms: 0, counts: Object.fromEntries(ACTIONS.map(({ id }) => [id, 0])) };

  let phase = 'ready'; // ready → (rest → go)×횟수 → ready → rest → talk → done
  let i = 0; // 모션을 다 하면 trials.length이고, 그때부터 설명 구간이다
  let elapsed = 0; // 이 단계에서 실제로 본 시간
  let last = null;

  const go = (next) => { phase = next; elapsed = 0; };
  const trial = () => trials[i];

  function finishTrial(result) {
    const { target } = Object.assign(trial(), { tried: true, ...result });
    i += 1;
    const isNext = trial() ? plan.grouped && trial().target !== target : plan.talkMs > 0; // 설명이 없는 순서는 한 번 더 쉬고 끝난다
    go(isNext ? 'ready' : 'rest');
  }

  return {
    ready() { if (phase === 'ready') go('rest'); },

    view() {
      const limit = { rest: plan.restMs, go: plan.windowMs, talk: plan.talkMs }[phase] ?? 0;
      return {
        phase,
        target: trial()?.target ?? null, // 설명 구간이면 null
        index: i,
        total: trials.length,
        leftMs: Math.max(0, limit - elapsed),
      };
    },

    step(t, { fired, startedAt, state }) {
      // 화면이 멈춰 보지 못한 시간은 시험한 시간으로 세지 않는다.
      const dt = last === null ? 0 : Math.min(t - last, CONFIG.lostMs);
      last = t;
      if (phase === 'ready' || phase === 'done') return;
      elapsed += dt;

      if (phase === 'rest') {
        if (fired && trial()) trial().early = (trial().early ?? 0) + 1;
        if (elapsed >= plan.restMaxMs || (elapsed >= plan.restMs && state !== 'moving')) go(trial() ? 'go' : plan.talkMs ? 'talk' : 'done');
        return;
      }

      if (phase === 'go') {
        if (fired === trial().target) return finishTrial({ ms: t - startedAt });
        if (fired) trial().wrong = (trial().wrong ?? 0) + 1;
        if (elapsed >= plan.windowMs) finishTrial({});
        return;
      }

      talk.ms = Math.min(elapsed, plan.talkMs);
      if (fired) talk.counts[fired] += 1;
      if (elapsed >= plan.talkMs) go('done');
    },

    report() {
      const times = (list) => list.map((x) => x.ms).filter((ms) => ms !== undefined);
      return {
        finished: phase === 'done',
        plan,
        rows: ACTIONS.map(({ id }) => {
          const mine = trials.filter((x) => x.tried && x.target === id);
          return {
            target: id,
            tries: mine.length,
            ok: times(mine).length,
            wrong: sum(mine, 'wrong'),
            early: sum(mine, 'early'),
            medianMs: median(times(mine)),
          };
        }),
        medianMs: median(times(trials)),
        talk: structuredClone(talk),
      };
    },
  };
}

const sec = (ms) => (ms === null ? '-' : `${(ms / 1000).toFixed(2)}초`);

// 화면의 표와 복사할 글이 같은 내용을 쓴다. 횟수, 시간, 기준값만 담고 손 좌표는 담지 않는다.
export function reportTables(r) {
  return [
    { title: `조건 (${r.finished ? '끝까지 함' : '끝까지 하지 않음'})`,
      head: ['모션의 길이', '같은 모션으로 보는 차이', '움직인 폭', '걸린 시간'],
      rows: [[`${CONFIG.minMs / 1000}~${CONFIG.maxMs / 1000}초`, `${CONFIG.sameMax} 이하`, `${CONFIG.sizeMax}배 안`, `${CONFIG.tempoMax}배 안`]] },
    { title: '상품을 든 채 한 모션', head: ['모션', '잰 횟수', '성공', '기준', '다른 모션으로 알아봄', '안내 전에 알아봄', '모션을 시작해 알아볼 때까지(가운데 값)'],
      rows: [
        ...r.rows.map((x) => [labelOf(x.target), `${x.tries}/${r.plan.tries}`, `${x.ok}번`, `${r.plan.okMin}번 이상`, `${x.wrong}번`, `${x.early}번`, sec(x.medianMs)]),
        ['전체', `${sum(r.rows, 'tries')}/${r.plan.tries * r.rows.length}`, `${sum(r.rows, 'ok')}번`, '-', `${sum(r.rows, 'wrong')}번`, `${sum(r.rows, 'early')}번`, sec(r.medianMs)],
      ] },
    { title: `평소처럼 설명할 때 잘못 알아본 수 (설명한 시간 ${Math.floor(r.talk.ms / 1000)}초/${r.plan.talkMs / 1000}초)`,
      head: ['모션', '수', '기준'],
      rows: ACTIONS.map(({ id, label, talkMax }) => [label, `${r.talk.counts[id]}번`, talkMax ? `${talkMax}번 이하` : '0번']) },
  ];
}

export function reportText(r) {
  const line = (cells) => `| ${cells.join(' | ')} |`;
  return reportTables(r)
    .map(({ title, head, rows }) => [`### ${title}`, '', line(head), line(head.map(() => '---')), ...rows.map(line)].join('\n'))
    .join('\n\n');
}
