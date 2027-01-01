// 손 기록(private/gesture/)을 규칙에 다시 넣어 등록과 실행을 센다. 횟수와 비율만 내고 좌표는 내지 않는다.
// 실행: node gesture/replay.mjs [견줄 옛 규칙이 든 폴더] [--held=고른 후보의 번호]
import { readFileSync, readdirSync } from 'node:fs';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import * as motionNow from './motion.mjs';
import * as registerNow from './register.mjs';
import { CANDIDATE_PLAN, readRecording } from './record.mjs';

// 고치기 전에 정한 나눔(LC-133, 2026-12-31). 이 기록에 규칙을 돌려 보기 전에 커밋했고, 그 뒤로 바꾸지 않는다.
// - 고칠 때 쓰는 것(dev): 모션마다 1~5번째, 설명의 앞 60초. 이유를 찾고 기준값을 고르는 데 쓴다.
// - 남겨 둔 것(held): 모션마다 6~10번째, 설명의 뒤 60초. 다 고친 뒤 확인에만 쓰고, 이 결과를 보고 기준값을 고르지 않는다.
// 확인할 때 등록에 쓰는 세 번은 1~5번째에서만 고른다. 그래서 등록에 쓴 것과 확인에 쓴 것이 겹치지 않는다.
// 실제로 쓰는 순서(먼저 등록하고 나중에 쓴다)와 같게 앞을 dev, 뒤를 held로 했다.
export const SPLIT = Object.freeze({
  file: 'hand-20261231044921221.jsonl', // 81초에서 멈춘 hand-20261231043150973.jsonl은 참고만 하고 기준값과 결과에 쓰지 않는다
  devTries: [1, 2, 3, 4, 5],
  heldTries: [6, 7, 8, 9, 10],
  devTalkMs: [0, 60000],
  heldTalkMs: [60000, 120000],
});

// R-3을 확인할 새 기록(LC-133, 2026-12-31). 규칙과 기준값은 기록하기 전(14:12)에 굳혔다.
// 확인 방법은 기록하는 도중(14:24:20 시작, 14:29:23 끝)인 14:26:45에, 파일을 열기 전에 커밋했고 그 뒤로 바꾸지 않는다.
// - 위의 기록은 결과를 이미 보았으므로 이제 전부 고칠 때 쓰는 것이다. R-3 확인에는 쓰지 않는다.
// - 확인할 기록: 위의 기록보다 뒤에 만든 것 가운데 끝까지 한 첫 기록. 전부 남겨 둔 것이고, 규칙과 기준값을 고르는 데 쓰지 않는다.
// - 모션마다 1번째부터 차례로 등록한다. 5번째까지 세 번이 모이지 않으면 등록 실패다.
// - 알아본 비율은 등록이 끝난 다음 번호부터 10번째까지로 잰다(5~7번). 그래서 등록에 쓴 것과 겹치지 않는다. 잘못 알아본 수는 설명 2분 전체로 잰다.
// - "다음 상품"만 이 기록에서 80%에 못 미쳤다. 규칙은 고치지 않고 모션을 다시 정해 한 번 더 잰다. 이 방법은 다시 기록하기 전에 커밋했다.
//   확인할 기록은 위의 새 기록보다 뒤에 만든 것 가운데 "다음 상품"을 10번째까지 한 첫 기록이다. 그 뒤는 하지 않아도 된다.
//   등록과 비율은 위와 같은 방법으로 재고, 위의 새 기록으로 등록한 두 모션과 비슷하면 등록 실패다. 잘못 알아본 수는 세 모션을 넣고 위의 새 기록의 설명 2분으로 센다.
export const CHECK = Object.freeze({ registerTries: [1, 2, 3, 4, 5], lastTry: 10, okMin: 0.8 });

// 설명하는 손짓을 모션으로 잘못 알아보는 수를 줄일 때의 나눔(LC-140, 2027-01-01). 규칙을 고치기 전에, 이 기록의 남겨 둔 부분을 보지 않고 정했다.
// - 고칠 때 쓰는 것(dev): 모션마다 1~5번째, 설명의 앞 3분. 전에 남긴 기록은 모두 여기에 든다.
// - 남겨 둔 것(held): 모션마다 6~10번째, 설명의 뒤 2분. 규칙을 굳혀 커밋하고 사용자가 새 모션을 고른 뒤 --held를 붙여 한 번만 확인하고, 그 결과를 보고 규칙이나 모션을 다시 고르지 않는다.
// - 기록할 때 등록되어 있던 모션을 넣고 처음부터 끝까지 이어서 돌린다. 고치기 전의 결과는 기록할 때 알아본 것(fired)이다.
// - "지금!"부터 다음 안내가 끝날 때까지(5.5초) 그 기능을 한 번이라도 알아보면 성공이다. 설명에서는 알아본 것이 모두 잘못이다.
export const TALK = Object.freeze({
  file: 'hand-20270101101542293.jsonl',
  devTries: [1, 2, 3, 4, 5],
  heldTries: [6, 7, 8, 9, 10],
  devTalkMs: [0, 180000],
  heldTalkMs: [180000, 300001],
});

const REST_MS = 2000; // 기록할 때 안내 사이의 시간
const NEXT_MS = 5490; // "지금!"부터 다음 "지금!" 바로 전까지
const TAKE_MS = 5350; // 기록에서 녹화 한 번으로 볼 수 있는 가장 긴 시간
const IDS = motionNow.ACTIONS.map(({ id }) => id);

const FOLDER = new URL('../private/gesture/', import.meta.url);

function open(file) {
  const { motions, rows } = readRecording(readFileSync(new URL(file, FOLDER), 'utf8'));
  const goes = Object.fromEntries(IDS.map((id) => [id, []])); // 기능마다 "지금!"이 나온 시각
  rows.forEach(({ t, guide }, i) => { if (guide.phase === 'go' && rows[i - 1].guide.phase !== 'go') (goes[guide.motion] ??= []).push(t); });
  return { motions, rows, goes, talk: rows.filter(({ guide }) => guide.phase === 'talk'), finished: rows.at(-1)?.guide.phase === 'done' };
}

// 이어진 번호 tries의 화면들: 첫 "지금!"의 2초 전부터 마지막 것의 다음 안내 전까지. at: "지금!"이 나온 시각들
function part({ rows, goes }, id, tries) {
  const at = tries.map((n) => goes[id][n - 1]);
  return { at, tries, rows: rows.filter(({ t }) => t >= at[0] - REST_MS && t < at.at(-1) + NEXT_MS) };
}

// 기록의 "지금!"에 녹화가 시작되도록 맞춰 등록을 돌린다. takes: [{ n: 몇 번째, why: 거절한 까닭, 받았으면 null }]
function register({ createRegistration, STEPS }, data, id, tries, saved = {}) {
  const { at, rows: frames } = part(data, id, tries);
  const plan = { ...STEPS, takeMs: Math.min(STEPS.takeMs, TAKE_MS), checkMs: 0 };
  const waitFrom = (t) => { plan.countMs = (at.find((go) => go > t) ?? Infinity) - t; };
  const reg = createRegistration(id, saved, plan);
  const takes = [];
  let phase = 'count';
  let n = null;
  waitFrom(frames[0].t);
  for (const { t, hands } of frames) {
    reg.step(t, hands);
    const view = reg.view();
    if (view.phase !== phase) {
      if (view.phase === 'take') n = tries[at.findLastIndex((go) => go <= t + 1)];
      if (phase === 'take') takes.push({ n, why: view.phase === 'rejected' ? view.reason.split('. ')[0] : null });
      if (view.phase === 'rejected' || view.phase === 'checkReady') reg.next();
      phase = reg.view().phase;
      if (phase === 'count') waitFrom(t);
    }
    if (reg.samples()) break;
  }
  return { takes, samples: reg.samples() };
}

// 번호마다 실행된 기능들
function use({ createRecognizer }, data, motions, id, tries) {
  const { at, rows: frames } = part(data, id, tries);
  const step = createRecognizer(motions);
  const fired = tries.map(() => []);
  for (const { t, hands } of frames) {
    const hit = step(t, hands).fired;
    if (hit) fired[Math.max(0, at.findLastIndex((go) => go <= t))].push(hit);
  }
  return fired;
}

// 설명 앞뒤 60초에 잘못 실행된 기능들
function talked({ createRecognizer }, { talk }, motions) {
  const step = createRecognizer(motions);
  const wrong = { dev: [], held: [] };
  for (const { t, hands } of talk) {
    const hit = step(t, hands).fired;
    if (hit) wrong[t - talk[0].t < SPLIT.devTalkMs[1] ? 'dev' : 'held'].push(hit);
  }
  return wrong;
}

// 옛 규칙이 쓸 때 놓친 까닭. 옛 규칙은 등록을 못 하므로 지금 규칙이 등록한 세 번(저장 형식이 같다)을 넣어 본다.
function whyMissed({ createWatcher }, data, id, n) {
  const { at, rows: frames } = part(data, id, [n]);
  const watch = createWatcher();
  const kinds = new Set(frames.flatMap(({ t, hands }) => (t < at[0] ? (watch(t, hands), []) : watch(t, hands).ended.map((e) => e.kind))));
  if (kinds.has('lost') || kinds.has('cut')) return '도중에 손을 놓쳐 끊김';
  if (kinds.has('long')) return '멈추지 않아 너무 길어짐';
  return kinds.size ? '움직임은 찾았으나 등록한 것과 다름' : '움직임을 찾지 못함';
}

const table = (title, head, body) => console.log([`### ${title}`, '', ...[head, head.map(() => '---'), ...body].map((cells) => `| ${cells.join(' | ')} |`), ''].join('\n'));
function tally(list) {
  const count = new Map();
  for (const x of list) count.set(x, (count.get(x) ?? 0) + 1);
  return count;
}
function reasons(title, byId) {
  const all = [...tally(Object.values(byId).flat()).keys()];
  table(title, ['결과', ...IDS.map(motionNow.labelOf), '합계'], all.map((why) => {
    const each = IDS.map((id) => byId[id].filter((x) => x === why).length);
    return [why, ...each, each.reduce((a, b) => a + b, 0)];
  }));
}

const show = (list) => (list.length ? [...tally(list)].map(([id, n]) => `${motionNow.labelOf(id)} ${n}번`).join(', ') : '0번');
const takesText = (takes) => takes.map(({ n, why }) => `${n}: ${why ?? '받음'}`).join(', ');

function report(name, rules, data, samples) {
  const TEN = [...SPLIT.devTries, ...SPLIT.heldTries];
  reasons(`${name}: 등록할 때, 한 번씩 따로 녹화한 결과 (모션마다 10번)`, Object.fromEntries(IDS.map((id) => [id,
    TEN.map((n) => {
      const { takes } = register(rules, data, id, [n]);
      if (!takes.length) throw new Error(`${id} ${n}번째 녹화가 끝나지 않았다`);
      return takes[0].why ?? '받음';
    })])));

  const motions = {};
  table(`${name}: 1~5번째를 차례로 해서 등록`, ['모션', '등록', '녹화마다의 결과'], IDS.map((id) => {
    const got = register(rules, data, id, SPLIT.devTries, motions);
    if (got.samples) motions[id] = got.samples;
    return [motionNow.labelOf(id), got.samples ? `됨(${got.takes.length}번 만에)` : '안 됨', takesText(got.takes)];
  }));

  const counts = (id, tries) => {
    const fired = use(rules, data, motions, id, tries);
    return [`${fired.filter((list) => list.includes(id)).length}/${tries.length}`, fired.flat().filter((x) => x !== id).length];
  };
  table(`${name}: 그 등록으로 쓸 때 알아본 수`, ['모션', '고칠 때 쓴 1~5번째(등록에 쓴 것도 들어 있음)', '남겨 둔 6~10번째', '다른 기능으로 알아봄'], IDS.map((id) => {
    const [dev, held] = [counts(id, SPLIT.devTries), counts(id, SPLIT.heldTries)];
    return [motionNow.labelOf(id), dev[0], held[0], dev[1] + held[1]];
  }));
  const talkRow = (what, used) => {
    const wrong = talked(rules, data, used);
    return [`${what}(${Object.keys(used).length}개)`, show(wrong.dev), show(wrong.held)];
  };
  table(`${name}: 설명 2분에 잘못 알아본 수`, ['넣은 모션', '고칠 때 쓴 앞 60초', '남겨 둔 뒤 60초'],
    [talkRow('위에서 등록된 것', motions), ...(samples ? [talkRow('지금 규칙이 등록한 것', samples)] : [])]);

  if (samples) {
    reasons(`${name}: 쓸 때 놓친 까닭 (지금 규칙이 등록한 모션을 넣어 봄, 모션마다 10번)`, Object.fromEntries(IDS.map((id) => {
      const fired = TEN.map((n) => use(rules, data, samples, id, [n])[0]);
      return [id, TEN.map((n, i) => (fired[i].includes(id) ? '알아봄' : whyMissed(rules, data, id, n)))];
    })));
  }
  return motions;
}

// data의 ids를 차례로 등록하고 확인한다(CHECK). saved: 이미 등록한 모션들, talk: 설명이 든 기록. 등록된 모션들을 돌려준다.
function check(title, rules, data, talk, ids = IDS, saved = {}) {
  const motions = { ...saved };
  const got = Object.fromEntries(ids.map((id) => {
    const { takes, samples } = register(rules, data, id, CHECK.registerTries, motions);
    if (samples) motions[id] = samples;
    return [id, { takes, samples }];
  }));
  table(`${title} (R-3)`, ['모션', '등록', '녹화마다의 결과', '알아본 수', '비율', '80% 이상', '다른 기능으로 알아봄'], ids.map((id) => {
    const { takes, samples } = got[id];
    const from = (samples ? takes : CHECK.registerTries).length + 1;
    const tries = Array.from({ length: CHECK.lastTry - from + 1 }, (_, i) => from + i);
    const fired = use(rules, data, motions, id, tries);
    const ok = fired.filter((list) => list.includes(id)).length;
    return [motionNow.labelOf(id), samples ? `됨(${takes.length}번 만에)` : '안 됨', takesText(takes), `${ok}/${tries.length}`,
      `${Math.round((100 * ok) / tries.length)}%`, ok / tries.length >= CHECK.okMin ? '예' : '아니요', fired.flat().filter((x) => x !== id).length];
  }));
  const { dev, held } = talked(rules, talk, motions);
  table(`${title}, 설명 2분에 잘못 알아본 수`, ['등록된 모션', '수'], [[`${Object.keys(motions).length}개`, show([...dev, ...held])]]);
  return motions;
}

const now = { ...motionNow, ...registerNow };
const held = Number(process.argv.find((x) => x.startsWith('--held='))?.slice(7) ?? 0);
const [oldFolder] = process.argv.slice(2).filter((x) => !x.startsWith('--held'));
const from = (file) => import(pathToFileURL(resolve(oldFolder, file)).href);
const old = oldFolder && { ...(await from('motion.mjs')), ...(await from('register.mjs')) };

const first = open(SPLIT.file);
const motions = report('지금 규칙', now, first);
if (old) report('옛 규칙', old, first, motions);

const recordings = () => readdirSync(FOLDER).filter((name) => /^hand-\d+\.jsonl$/.test(name)).sort();
const later = recordings().filter((name) => name > SPLIT.file).map(open);
const fresh = later.find(({ finished }) => finished);
if (!fresh) console.log('R-3을 확인할 새 기록이 아직 없다.');
else {
  const again = later.slice(later.indexOf(fresh) + 1).find(({ rows }) => rows.some(({ guide }) => guide.motion === 'chat')); // 다음 모션으로 넘어갔으면 앞의 10번을 다 한 것이다
  for (const [name, rules] of [['지금 규칙', now], ...(old ? [['옛 규칙', old]] : [])]) {
    const { next: _, ...others } = check(`${name}: 새 기록으로 확인`, rules, fresh, fresh);
    if (again) check(`${name}: "다음 상품"만 다시 기록해 확인`, rules, again, fresh, ['next'], others);
  }
  if (!again) console.log('"다음 상품"을 다시 확인할 기록이 아직 없다.');
}

// 설명하는 손짓(LC-140). part: 'dev' 또는 'held', chosen: "다음 상품"에 쓰기로 고른 후보. 있으면 지금 규칙의 "다음 상품"은 그 모션과 그 기록으로 센다.
function talkReport(part, name, { motions, rows, goes, talk }, chosen) {
  const used = chosen ? { ...motions, next: chosen.samples } : motions;
  const step = motionNow.createRecognizer(used);
  const hits = { '고치기 전': [], '지금 규칙': [] };
  for (const { t, hands, fired } of rows) {
    const hit = step(t, hands).fired;
    if (fired) hits['고치기 전'].push({ t, id: fired });
    if (hit) hits['지금 규칙'].push({ t, id: hit });
  }
  const [from, to] = TALK[`${part}TalkMs`].map((ms) => talk[0].t + ms);
  const tries = TALK[`${part}Tries`];
  table(name, ['모션', ...Object.keys(hits).flatMap((when) => [`${when}: 알아본 수`, `${when}: 다른 기능으로`, `${when}: 설명에서 잘못`])], IDS.map((id) => [motionNow.labelOf(id),
    ...Object.entries(hits).flatMap(([when, list]) => {
      const during = chosen && id === 'next' && when === '지금 규칙' ? use(now, chosen.data, used, chosen.name, tries)
        : tries.map((n) => list.filter(({ t }) => t >= goes[id][n - 1] && t < goes[id][n - 1] + NEXT_MS).map((h) => h.id));
      return [`${during.filter((ids) => ids.includes(id)).length}/${tries.length}`, during.flat().filter((x) => x !== id).length,
        list.filter((h) => h.id === id && h.t >= from && h.t < to).length];
    })]));
}

// 평소 손짓과의 차이: 설명에서 처음으로 잘못 알아보게 되는 sameMax. 클수록 평소 손짓과 다르다.
const FAR = { step: 0.01, count: 64 };
function farFrom(talks, name, samples) {
  const wrongAt = (i) => talks.some((rows) => {
    const step = motionNow.createRecognizer({ [name]: samples }, motionNow.CONFIG.sameMax + i * FAR.step);
    return rows.some(({ t, hands }) => step(t, hands).fired);
  });
  if (!wrongAt(FAR.count)) return FAR.count;
  let [no, yes] = [0, FAR.count];
  while (yes - no > 1) {
    const i = (no + yes) >> 1;
    if (wrongAt(i)) yes = i;
    else no = i;
  }
  return yes;
}

// "다음 상품"의 새 모션 고르기(LC-140). 후보를 기록하기 전에 정해 커밋했고, 그 뒤로 바꾸지 않는다.
// - 기록: TALK의 기록보다 뒤에 만든 것 가운데 후보 3개를 끝까지 한 첫 기록
// - 등록: 1~5번째에서 차례로. 세 번이 모이지 않거나 채팅, 방송 종료의 모션과 비슷하면 뺀다.
// - 알아본 수: 6~10번째. 잘못 알아본 수: 고칠 때 쓰는 설명 9분(전에 남긴 2분 세 개와 TALK의 앞 3분). 남겨 둔 설명은 넣지 않는다.
// - 잘못 알아본 것이 0번이고 5번 중 4번 이상 알아본 것만 남긴다. 가장 많이 알아본 것, 같으면 평소 손짓과 차이가 큰 것, 그것도 같으면 먼저 기록한 것을 추천한다.
function choose(data, talks) {
  const { next: _, ...others } = data.motions;
  const list = CANDIDATE_PLAN.targets.map((name) => {
    const { takes, samples } = register(now, data, name, TALK.devTries, others);
    if (!samples) return { name, takes };
    const motions = { ...others, [name]: samples };
    const during = use(now, data, motions, name, TALK.heldTries);
    const wrong = talks.flatMap((rows) => {
      const step = motionNow.createRecognizer(motions);
      return rows.filter(({ t, hands }) => step(t, hands).fired === name);
    }).length;
    return { name, data, takes, samples, wrong, ok: during.filter((ids) => ids.includes(name)).length, mixed: during.flat().filter((x) => x !== name).length,
      far: wrong ? 0 : farFrom(talks, name, samples) };
  });
  const [best] = list.filter((c) => c.samples && !c.wrong && c.ok >= 4).sort((a, b) => b.ok - a.ok || b.far - a.far);
  table('LC-140: "다음 상품"의 새 모션 후보', ['후보', '등록', '녹화마다의 결과', '알아본 수(6~10번째)', '다른 기능으로', '설명 9분에서 잘못', '평소 손짓과 차이', '추천'],
    list.map((c) => [c.name, c.samples ? '됨' : '안 됨', takesText(c.takes), ...(c.samples
      ? [`${c.ok}/${TALK.heldTries.length}`, c.mixed, c.wrong, c.wrong ? '-' : `${(motionNow.CONFIG.sameMax + c.far * FAR.step).toFixed(2)}${c.far === FAR.count ? ' 이상' : ''}`]
      : ['-', '-', '-', '-']), c === best ? '추천' : '']));
  if (!best) console.log('남은 후보가 없다.');
  return list;
}

const talking = open(TALK.file);
talkReport('dev', 'LC-140: 고칠 때 쓰는 1~5번째와 설명 앞 3분', talking);
const names = recordings();
const made = names.filter((name) => name > TALK.file).map(open).find((data) => data.finished && data.goes[CANDIDATE_PLAN.targets[0]]);
if (!made) console.log('새 모션 후보를 기록한 것이 아직 없다.');
else {
  for (const id of ['chat', 'end']) {
    if (JSON.stringify(made.motions[id]) !== JSON.stringify(talking.motions[id])) console.log(`주의: 후보를 기록할 때의 "${motionNow.labelOf(id)}" 모션이 ${TALK.file}의 것과 다르다.`);
  }
  const before = names.filter((name) => name < TALK.file).map(open).map(({ talk }) => talk).filter((talk) => talk.length);
  const list = choose(made, [...before, talking.talk.filter(({ t }) => t < talking.talk[0].t + TALK.devTalkMs[1])]);
  if (held) {
    const chosen = list[held - 1];
    if (!chosen?.samples) throw new Error(`등록되지 않아 확인할 수 없다: 후보 ${held}`);
    talkReport('held', `LC-140: 남겨 둔 6~10번째와 설명 뒤 2분. 지금 규칙의 "다음 상품"은 ${chosen.name}이고, 그 6~10번째는 고를 때 본 것이다`, talking, chosen);
  }
}
