// context.js 자체 검사. 실행: node .claude/hooks/context.test.js
'use strict';
const assert = require('assert');
const fs = require('fs');
const os = require('os');
const path = require('path');
const { execFileSync, spawnSync } = require('child_process');
const { handle, measure } = require('./context.js');

const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'ctx-test-'));
process.env.CLAUDE_PROJECT_DIR = tmp;
const stateDir = path.join(tmp, '.claude', 'session-state');

// 모의 대화 기록: 마지막 주 대화 응답의 사용량이 점유 토큰이 된다
let files = 0;
const line = (tokens, extra = {}) => JSON.stringify({ type: 'assistant', isSidechain: false, message: { model: 'claude-sonnet-5-5', usage: { input_tokens: 1000, cache_read_input_tokens: tokens - 3000, cache_creation_input_tokens: 2000, output_tokens: 500 } }, ...extra });
const write = (lines) => {
  const file = path.join(tmp, `t${++files}.jsonl`);
  fs.writeFileSync(file, `${lines.join('\n')}\n`);
  return file;
};
const transcript = (tokens, after = []) => write([line(100000), line(tokens), line(900000, { isSidechain: true }), ...after]);

// ---- 측정: 입력 + 캐시 생성 + 캐시 읽기(출력 제외), 하위 에이전트 줄 무시 ----
assert.strictEqual(measure(transcript(262134)), 262134);
assert.strictEqual(measure(write([line(300000, { message: { model: 'my-gateway-model', usage: { input_tokens: 300000 } } })])), 300000, '창 크기를 몰라도 토큰은 잰다');
assert.strictEqual(measure(path.join(tmp, 'missing.jsonl')), null);
assert.strictEqual(measure(undefined), null);
assert.strictEqual(measure(write(['{broken', JSON.stringify({ type: 'user', message: { content: 'x' } })])), null);
assert.strictEqual(measure(transcript(700000, [JSON.stringify({ type: 'system', subtype: 'compact_boundary' })])), null);
assert.strictEqual(measure(transcript(300000, [JSON.stringify({ type: 'assistant', message: { model: '<synthetic>', usage: { input_tokens: 0 } } })])), 300000, '사용량 0 항목은 건너뛴다');
assert.strictEqual(measure(transcript(260000, [JSON.stringify({ type: 'user', message: { content: 'x'.repeat(2 * 1024 * 1024) } })])), 260000, '긴 도구 결과 뒤');

// ---- 기준 폴더와 역할 worktree ----
const base = path.join(tmp, 'base');
const git = (...args) => execFileSync('git', ['-C', base, '-c', 'user.name=t', '-c', 'user.email=t@t', ...args], { stdio: 'ignore' });
fs.mkdirSync(base);
git('init', '-q');
git('commit', '-q', '--allow-empty', '-m', 'init');
const folders = { M: base };
for (const role of ['A', 'B', 'C', 'none']) {
  folders[role] = path.join(tmp, `wt-${role}`);
  git('worktree', 'add', '-q', '--detach', folders[role]);
}
for (const role of ['M', 'A', 'B', 'C']) {
  fs.mkdirSync(path.join(folders[role], '.claude'), { recursive: true });
  fs.writeFileSync(path.join(folders[role], '.claude', 'session-role'), `${role}\n`);
}
const records = path.join(base, '.claude', 'session-state');
const recordFile = (role) => path.join(records, `context-${role}.json`);
const recorded = (role) => (fs.existsSync(recordFile(role)) ? JSON.parse(fs.readFileSync(recordFile(role), 'utf8')) : null);
const forget = () => fs.rmSync(records, { recursive: true, force: true });
// 시작 폴더(start)가 기록 첫머리에 남은 세션 기록
const session = (start, tokens, after) => {
  const file = transcript(tokens, after);
  fs.writeFileSync(file, `${JSON.stringify({ type: 'queue-operation' })}\n${JSON.stringify({ type: 'attachment', cwd: folders[start] })}\n${fs.readFileSync(file, 'utf8')}`);
  return file;
};
let sids = 0;
// 같은 세션 식별자를 이어 쓰는 역할 세션
const open = (start) => {
  const sid = `s${++sids}-${start}`;
  return (event, tokens, extra = {}, now = start) => handle(event, { session_id: sid, cwd: folders[now], transcript_path: session(start, tokens), ...extra });
};
const text = (out) => (!out ? '' : out.reason || out.hookSpecificOutput.additionalContext);

// ---- CTX-01: 25만에서 한 번, 10만마다 다시. 턴 중(batch)과 턴 끝(stop) ----
for (const role of ['M', 'A', 'B', 'C']) {
  const run = open(role);
  const expect = (out, tokens, name) => {
    if (role === 'M') {
      assert.match(text(out), new RegExp(`컨텍스트 ${tokens} 토큰\\(기준 250000\\)[\\s\\S]*ledger\\.md[\\s\\S]*/compact[\\s\\S]*/clear[\\s\\S]*PushNotification`), name);
      assert.doesNotMatch(text(out), /\[컨텍스트 알림\]/, name);
    } else {
      assert.match(text(out), new RegExp(`SendMessage[\\s\\S]*결과 전달을 대신하지 않는다[\\s\\S]*\\n\\[컨텍스트 알림\\] ${role} ${tokens} 토큰, \\d{4}-\\d\\d-\\d\\dT`), name);
    }
  };
  assert.strictEqual(run('batch', 249999), null, `${role} 미만(턴 중)`);
  assert.strictEqual(run('stop', 249999), null, `${role} 미만(턴 끝)`);
  const first = run('batch', 250000);
  assert.strictEqual(first.hookSpecificOutput.hookEventName, 'PostToolBatch');
  assert.strictEqual(first.decision, undefined, '턴 중에는 막지 않는다');
  expect(first, 250000, `${role} 턴 중 첫 알림`);
  assert.strictEqual(run('batch', 260000), null, `${role} 되풀이 안 함`);
  assert.strictEqual(run('stop', 349999), null, `${role} 10만 전`);
  const again = run('stop', 350000);
  assert.strictEqual(again.decision, 'block', `${role} 턴 끝`);
  expect(again, 350000, `${role} 10만 뒤`);
  assert.strictEqual(run('batch', 449999), null);
  expect(run('batch', 455000), 455000, `${role} 또 10만 뒤`);
  // 기준 아래로 내려갔다가 다시 넘으면 새로 알린다
  assert.strictEqual(run('batch', 90000), null);
  expect(run('batch', 251000), 251000, `${role} 다시 넘음`);
  // 압축 뒤에도 25만 이상이면 한 번 알린다. 이어서 열기는 그대로다
  run('sessionstart', 251000, { source: 'resume' });
  assert.strictEqual(run('batch', 252000), null, `${role} resume`);
  run('sessionstart', 251000, { source: 'compact' });
  expect(run('batch', 253000), 253000, `${role} 압축 뒤`);
  // 훅이 이어 붙인 턴의 끝에서는 막지 않고, 알림을 써 버리지 않는다
  const late = open(role);
  assert.strictEqual(late('stop', 300000, { stop_hook_active: true }), null, `${role} stop_hook_active`);
  expect(late('batch', 300000), 300000, `${role} 다음 이벤트에서 알림`);
  // 백그라운드 작업이 돌고 있어도 알린다
  assert.strictEqual(open(role)('stop', 300000, { background_tasks: [{ id: 't' }] }).decision, 'block');
  // 측정 불가
  for (const bad of [path.join(tmp, 'missing.jsonl'), undefined, session(role, 700000, [JSON.stringify({ type: 'system', subtype: 'compact_boundary' })])]) {
    for (const event of ['batch', 'stop']) assert.strictEqual(open(role)(event, 900000, { transcript_path: bad }), null, `${role} 측정 불가 ${event}`);
  }
  // 하위 에이전트
  for (const extra of [{ agent_id: 'x' }, { agent_id: 'x', agent_type: 'Explore' }, { agent_type: 'general-purpose' }, { agent_type: 'a-worker' }, { agent_type: 'b-evaluator' }, { agent_id: 'x', agent_type: 'mother' }]) {
    for (const event of ['batch', 'stop']) assert.strictEqual(open(role)(event, 900000, extra), null, `${role} ${JSON.stringify(extra)} ${event}`);
  }
  // 지금 폴더가 다른 역할의 폴더여도 시작 폴더의 역할이다
  for (const now of ['M', 'A', 'C', 'none']) expect(open(role)('batch', 300000, {}, now), 300000, `시작 ${role}, 지금 ${now}`);
}
// CLI --agent 의 주 대화는 같은 역할의 표식일 때만
assert.ok(open('M')('batch', 300000, { agent_type: 'mother' }));
assert.ok(open('C')('batch', 300000, { agent_type: 'planner' }));
for (const [role, agent] of [['A', 'planner'], ['A', 'mother'], ['M', 'planner'], ['C', 'mother']]) assert.strictEqual(open(role)('batch', 300000, { agent_type: agent }), null, `${role} ${agent}`);
// 표식 없음: 역할을 선언해도 알림이 없다
for (const now of ['M', 'A', 'C', 'none']) for (const event of ['batch', 'stop']) assert.strictEqual(open('none')(event, 900000, {}, now), null, `표식 없음, 지금 ${now} ${event}`);
handle('prompt', { session_id: 'declared', cwd: folders.none, prompt: '너는 이 프로젝트의 세션 M(마더)다.' });
for (const event of ['batch', 'stop']) assert.strictEqual(handle(event, { session_id: 'declared', cwd: folders.none, transcript_path: session('none', 900000) }), null, `선언만 한 M ${event}`);

// ---- 점유 토큰 기록: A·B·C 만, 턴 끝에. 새 세션·압축·초기화 직후는 측정 불가 ----
for (const role of ['A', 'B', 'C']) {
  const run = open(role);
  forget();
  run('batch', 300000);
  assert.strictEqual(recorded(role), null, '턴 중에는 기록하지 않는다');
  run('stop', 421000);
  const r = recorded(role);
  assert.deepStrictEqual(Object.keys(r), ['role', 'tokens', 'at']);
  assert.deepStrictEqual([r.role, r.tokens], [role, 421000]);
  assert.ok(Math.abs(Date.now() - Date.parse(r.at)) < 60000);
  run('stop', 88000, { stop_hook_active: true });
  assert.strictEqual(recorded(role).tokens, 88000);
  for (const bad of [path.join(tmp, 'missing.jsonl'), undefined]) {
    run('stop', 421000);
    run('stop', 0, { transcript_path: bad });
    assert.strictEqual(recorded(role).tokens, '측정 불가', String(bad));
  }
  // 새 세션 시작(이 앱은 /clear 뒤를 startup 으로 알린다)·압축·초기화 직후에는 이전 값을 남기지 않는다. 새 세션은 기록 파일이 아직 없을 수 있다
  for (const source of ['startup', 'compact', 'clear']) {
    run('stop', 421000);
    assert.strictEqual(run('sessionstart', 421000, { source }), null);
    assert.strictEqual(recorded(role).tokens, '측정 불가', source);
  }
  run('stop', 421000);
  assert.strictEqual(run('sessionstart', 0, { source: 'startup', transcript_path: path.join(tmp, 'not-yet.jsonl') }), null);
  assert.strictEqual(recorded(role).tokens, '측정 불가');
  run('stop', 421000);
  assert.strictEqual(run('sessionstart', 421000, { source: 'resume' }), null);
  assert.strictEqual(run('precompact', 421000, { trigger: 'auto' }), null);
  assert.strictEqual(recorded(role).tokens, 421000);
  // 마더 폴더로 옮겨도 기록만 하고 마더의 복원을 하지 않는다
  assert.strictEqual(run('sessionstart', 421000, { source: 'clear' }, 'M'), null);
}
forget();
for (const role of ['M', 'none']) { open(role)('stop', 421000); open(role)('sessionstart', 421000, { source: 'startup' }); }
for (const extra of [{ agent_type: 'general-purpose' }, { agent_id: 'x' }, { agent_type: 'planner' }, { agent_type: 'a-worker' }]) open('A')('stop', 421000, extra);
assert.deepStrictEqual(['M', 'A', 'B', 'C', 'none'].map(recorded), [null, null, null, null, null]);

// ---- 마더의 복원 ----
const ledger = path.join(stateDir, 'ledger.md');
const m = (event, extra = {}) => handle(event, { session_id: 'm1', cwd: folders.M, transcript_path: session('M', 100000), ...extra });
const startPrompt = (sid, role, now) => handle('prompt', { session_id: sid, cwd: folders[now], prompt: `너는 이 프로젝트의 세션 ${role}(${{ M: '마더', C: '기획' }[role]})다. 역할 파일을 읽어라.` });
const roleOf = (sid) => JSON.parse(fs.readFileSync(path.join(stateDir, `${sid}.json`), 'utf8')).role;
assert.strictEqual(startPrompt('m1', 'M', 'M'), null, '작업 기록이 없으면 시작 때 넣지 않는다');
fs.mkdirSync(stateDir, { recursive: true });
fs.writeFileSync(ledger, '| #9 | 1 | feat/x → develop | #10 | abc1234 | 2 | 승인 대기 | 인수 예 | 판정 PASS | 사용자 승인 |');
assert.match(startPrompt('m1', 'M', 'M').hookSpecificOutput.additionalContext, /역할 시작[\s\S]*승인 대기/);
for (const agent of ['a-worker', 'b-evaluator', 'general-purpose']) {
  assert.strictEqual(m('precompact', { agent_type: agent }), null, agent);
  assert.strictEqual(m('sessionstart', { agent_type: agent, source: 'compact' }), null, agent);
}
assert.strictEqual(m('precompact', { trigger: 'manual' }), null);
assert.ok(fs.existsSync(path.join(stateDir, 'M-main.snapshot.json')));
const restored = m('sessionstart', { source: 'compact' }).hookSpecificOutput.additionalContext;
assert.match(restored, /압축 직후[\s\S]*세션 M\(마더\)다/);
assert.match(restored, /#10 \| abc1234 \| 2 \| 승인 대기/);
assert.match(restored, /대조 전에는 배정, 게시, 머지를 하지 않는다/);
assert.match(m('sessionstart', { source: 'clear' }).hookSpecificOutput.additionalContext, /초기화 직후[\s\S]*승인 대기/);
for (const source of ['startup', 'resume']) assert.strictEqual(m('sessionstart', { source }), null, source);
// 표식은 선언보다 우선하고, 한 번 등록된 역할은 다른 선언으로 바뀌지 않는다. C·미등록·없어진 역할에는 복원이 없다
startPrompt('m2', 'C', 'M');
assert.strictEqual(roleOf('m2'), 'M');
startPrompt('c1', 'C', 'none');
startPrompt('c1', 'M', 'none');
assert.strictEqual(roleOf('c1'), 'C');
assert.strictEqual(handle('sessionstart', { session_id: 'c1', cwd: folders.none, source: 'compact' }), null);
assert.strictEqual(handle('sessionstart', { session_id: 'c-marked', cwd: folders.C, source: 'compact', transcript_path: session('C', 100000) }), null);
handle('prompt', { session_id: 'old1', cwd: folders.none, prompt: '너는 이 프로젝트의 세션 A(개발 관리)다.' });
assert.strictEqual(fs.existsSync(path.join(stateDir, 'old1.json')), false);
// 시작 프롬프트를 다시 넣어도 알린 값은 지워지지 않는다
const mother = open('M');
mother('batch', 300000);
startPrompt(`s${sids}-M`, 'M', 'M');
assert.strictEqual(mother('batch', 310000), null);

// ---- 훅 등록 ----
const settings = JSON.parse(fs.readFileSync(path.join(__dirname, '..', 'settings.json'), 'utf8'));
const registered = (event, arg) => (settings.hooks[event] || []).some((g) => g.hooks.some((h) => new RegExp(`context\\.js ${arg}$`).test(h.args.join(' '))));
for (const [event, arg] of [['UserPromptSubmit', 'prompt'], ['PostToolBatch', 'batch'], ['Stop', 'stop'], ['PreCompact', 'precompact'], ['SessionStart', 'sessionstart']]) assert.ok(registered(event, arg), event);
assert.deepStrictEqual(settings.hooks.SessionStart[0].matcher.split('|').sort(), ['clear', 'compact', 'startup']);
assert.strictEqual(settings.hooks.PostToolBatch[0].matcher, undefined);
// CTX-03: 자동 압축 안전장치
assert.strictEqual(settings.autoCompactWindow, 400000);

// ---- 오류가 세션을 막지 않는다(명령으로 실행: 종료 0, 출력 없음) ----
const cli = (event, stdin, env = {}) => {
  const r = spawnSync(process.execPath, [path.join(__dirname, 'context.js'), event], { input: stdin, encoding: 'utf8', env: { ...process.env, ...env } });
  return [r.status, r.stdout];
};
for (const event of ['batch', 'stop', 'sessionstart', 'precompact', 'prompt']) for (const bad of ['', 'not json', 'null', '[]', JSON.stringify({ transcript_path: tmp, cwd: 7 })]) assert.deepStrictEqual(cli(event, bad), [0, ''], `${event} ${bad.slice(0, 20)}`);
const over = JSON.stringify({ session_id: 'cli', cwd: folders.A, transcript_path: session('A', 880000) });
assert.match(cli('batch', `﻿${over}`)[1], /컨텍스트 알림/, '정상 실행(BOM)');
// 상태를 쓸 수 없으면 알림 없이 통과한다(알린 값을 남기지 못하면 되풀이해 막게 된다)
fs.writeFileSync(path.join(tmp, 'not-a-folder'), 'x');
for (const event of ['batch', 'stop']) assert.deepStrictEqual(cli(event, over, { CLAUDE_PROJECT_DIR: path.join(tmp, 'not-a-folder') }), [0, ''], `상태 쓰기 실패 ${event}`);
forget();
fs.mkdirSync(path.dirname(records), { recursive: true });
fs.writeFileSync(records, 'not a folder');
assert.deepStrictEqual(cli('stop', over), [0, ''], '점유 토큰 쓰기 실패');

fs.rmSync(tmp, { recursive: true, force: true });
console.log('context.test.js: 통과');
