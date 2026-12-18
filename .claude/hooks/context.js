#!/usr/bin/env node
// 컨텍스트 훅(Issue #54). 표식 M·A·B·C 세션의 주 대화가 25만 토큰 이상이면 도구 실행 뒤(batch)와 턴 끝(stop)에
// 알림 지시를 한 번 내고, 10만이 더 늘 때마다 다시 낸다. A·B·C의 점유 토큰은 턴 끝에 기준 폴더의
// session-state/context-<A|B|C>.json 에 남긴다. 마더에게는 압축·초기화 뒤에 역할과 작업 기록을 다시 넣어 준다.
// 하위 에이전트와 표식 없는 세션에는 알리지 않고, 오류가 나면 아무것도 하지 않고 통과한다.
// 이 훅은 /compact나 /clear를 실행하지 못한다. 실행 수단과 한계는 docs/operations/harness.md에 있다.
// 사용: node context.js <prompt|batch|stop|precompact|sessionstart>  (훅 입력 JSON은 stdin)
'use strict';
const fs = require('fs');
const path = require('path');
const { execFileSync } = require('child_process');
const { sessionRole, NOTICE } = require('./handoff.js');

const THRESHOLD = 250000;
const STEP = 100000; // 같은 구간에서 다시 알리려면 이만큼 더 늘어야 한다
const RECORDED = ['A', 'B', 'C']; // 점유 토큰을 파일로 남기는 역할. 알림 대상은 여기에 M을 더한 것이다
const UNMEASURED = '측정 불가';
// 기록을 지우는 세션 시작. 데스크톱 앱은 /clear 뒤의 새 세션을 startup 으로 알린다(관찰, PR #53 R1-1). 마더의 복원은 compact·clear 만이다.
const RESET_SOURCES = ['startup', 'compact', 'clear'];
const MAIN_AGENT_ROLE = { mother: 'M', planner: 'C' };
// 서브에이전트는 마더의 작업 폴더에서 돌아 표식이 같다. 그 이벤트에는 관여하지 않는다.
const isSub = (agentType) => !!agentType && !MAIN_AGENT_ROLE[agentType];

const git = (cwd, ...args) => {
  try {
    return execFileSync('git', ['-C', cwd, ...args], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] }).trim();
  } catch {
    return '';
  }
};

// 마지막 주 대화 응답의 input + cache_creation + cache_read 토큰. 값을 얻지 못하면 null(측정 불가)이다.
// 도구 결과가 뒤에 길게 붙어도 응답이 보이도록 끝 4MB를 읽는다.
function measure(transcriptPath) {
  let lines;
  try {
    const size = fs.statSync(transcriptPath).size;
    const fd = fs.openSync(transcriptPath, 'r');
    const len = Math.min(size, 4 * 1024 * 1024);
    const buf = Buffer.alloc(len);
    try {
      fs.readSync(fd, buf, 0, len, size - len);
    } finally {
      fs.closeSync(fd);
    }
    lines = buf.toString('utf8').split('\n');
  } catch {
    return null;
  }
  for (let i = lines.length - 1; i >= 0; i--) {
    let entry;
    try {
      entry = JSON.parse(lines[i]);
    } catch {
      continue;
    }
    if (entry.isSidechain) continue;
    // 압축 직후에는 다음 응답이 올 때까지 사용량이 없다
    if (entry.isCompactSummary || entry.subtype === 'compact_boundary') return null;
    const usage = entry.message && entry.message.usage;
    if (!usage || typeof usage.input_tokens !== 'number') continue;
    const tokens = usage.input_tokens + (usage.cache_creation_input_tokens || 0) + (usage.cache_read_input_tokens || 0);
    if (tokens > 0) return tokens; // API 오류 안내처럼 사용량이 0인 항목은 응답이 아니다
  }
  return null;
}

const readJson = (file) => {
  try {
    return JSON.parse(fs.readFileSync(file, 'utf8'));
  } catch {
    return null;
  }
};
const writeJson = (file, data) => {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, JSON.stringify({ ...data, updated: new Date().toISOString() }, null, 1));
};

function paths(input, dir) {
  const cwd = input.cwd || process.cwd();
  const top = git(cwd, 'rev-parse', '--show-toplevel') || cwd;
  const isWorktree = git(cwd, 'rev-parse', '--git-dir') !== git(cwd, 'rev-parse', '--git-common-dir');
  return { dir, cwd, top, key: isWorktree ? path.basename(top) : 'main' };
}

// 마더의 복원에서 역할은 worktree의 표식 파일, CLI의 --agent, 시작 프롬프트의 역할 선언 순으로 정한다.
const marker = (p) => {
  try {
    return fs.readFileSync(path.join(p.top, '.claude', 'session-role'), 'utf8').trim().toUpperCase();
  } catch {
    return '';
  }
};
function roleOf(input, p, state) {
  return marker(p) || MAIN_AGENT_ROLE[input.agent_type] || (state && state.role) || '';
}

// 점유 토큰 기록. 마더가 읽는 곳(기준 폴더의 session-state)에 역할마다 최신 값 하나를 덮어쓴다. 대화 내용은 담지 않는다.
function record({ role, dir }, tokens) {
  const common = git(dir, 'rev-parse', '--git-common-dir'); // worktree 에서는 기준 폴더의 .git 이다
  if (!common) return;
  const file = path.join(path.dirname(path.resolve(dir, common)), '.claude', 'session-state', `context-${role}.json`);
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, JSON.stringify({ role, tokens, at: new Date().toISOString() }));
}

// 마더의 복구 기록은 작업 기록(ledger.md) 하나다. 따로 복구 파일을 두지 않는다.
const recordPath = (dir) => path.join(dir, 'ledger.md');
const snapshotPath = (p) => path.join(p.dir, `M-${p.key}.snapshot.json`);

function instruction(role, tokens, ledger) {
  const head = `[컨텍스트 알림 필요] 컨텍스트 ${tokens} 토큰(기준 ${THRESHOLD}). 하던 일은 멈추지 않는다.`;
  if (role !== 'M') {
    return [
      `${head} 지금 마더 세션에 SendMessage로 아래 한 줄만 보내고 계속한다. 이 알림은 결과 전달을 대신하지 않는다. 마더에게 보낼 수 없으면 자기 응답에서 알린다.`,
      `${NOTICE} ${role} ${tokens} 토큰, ${new Date().toISOString()}`,
    ].join('\n');
  }
  return [
    head,
    `1. 작업 기록(${ledger})을 지금 상태로 고친다: 작업·PR·브랜치·제출 SHA·라운드·상태, A·B에 보낸 배정과 아직 인수하지 않은 결과, 승인 대기 중인 PR과 SHA, 미완료 검사, 다음 행동. 이 파일은 저장소 밖 로컬 상태라 Bash로 쓴다.`,
    '2. 바로 사용자에게 알리고 입력을 요청한다. 작업이 이어지면 "입력 요청: 이 세션에 /compact", 작업 사이면 "입력 요청: 이 세션에 /clear, 이어서 시작 프롬프트"를 적고 마더 시작 프롬프트 전문을 붙인다(.claude/agents/mother.md의 컨텍스트 알림). 같은 문구를 PushNotification 도구로 보낸다(없으면 ToolSearch "select:PushNotification", 불러올 수 없으면 문구만 적는다). /compact와 /clear는 사용자가 입력한다.',
  ].join('\n');
}

// 25만 이상이면 알림 지시를, 아니면 null. 알린 값을 세션 상태에 남겨 10만이 더 늘기 전에는 되풀이하지 않는다.
function notice(event, role, tokens, session, dir) {
  if (tokens === null) return null;
  const state = readJson(session) || {};
  if (tokens < THRESHOLD) {
    if (state.noticed) writeJson(session, { ...state, noticed: 0 });
    return null;
  }
  if (state.noticed && tokens < state.noticed + STEP) return null;
  writeJson(session, { ...state, noticed: tokens });
  const text = instruction(role, tokens, recordPath(dir));
  return event === 'stop' ? { decision: 'block', reason: text } : { hookSpecificOutput: { hookEventName: 'PostToolBatch', additionalContext: text } };
}

function recovery(p, why) {
  const file = recordPath(p.dir);
  let record = '';
  try {
    record = fs.readFileSync(file, 'utf8').slice(-3000);
  } catch {}
  const snap = readJson(snapshotPath(p));
  return [
    `[컨텍스트 복구: ${why}] 너는 세션 M(마더)다. 역할 파일 .claude/agents/mother.md의 '시작과 재시작'을 다시 수행한다.`,
    snap ? `압축 직전 자동 기록(${snap.at}): 브랜치 ${snap.branch || '(detached)'}, HEAD ${snap.head}, 미커밋 변경 ${snap.dirty.length}개${snap.dirty.length ? ` (${snap.dirty.slice(0, 8).join(', ')})` : ''}.` : '',
    record
      ? `작업 기록(${file})의 끝부분:\n${record}\n기록의 PR·SHA·A·B 배정 상태를 실제 상태(git, gh)와 대조한 뒤에 이어 간다. 대조 전에는 배정, 게시, 머지를 하지 않는다.`
      : `작업 기록 파일(${file})이 없다. 열린 PR과 git 상태에서 현재 작업을 확인한다.`,
  ]
    .filter(Boolean)
    .join('\n');
}

function handle(event, input) {
  const root = process.env.CLAUDE_PROJECT_DIR || input.cwd || process.cwd();
  const dir = path.join(root, '.claude', 'session-state');
  const session = path.join(dir, `${input.session_id || 'unknown'}.json`);

  if (event === 'prompt') {
    // 역할 선언("세션 M(마더)다")만 등록한다. 다른 역할을 언급만 한 문장으로는 바뀌지 않는다.
    const m = String(input.prompt || '').match(/세션\s*([CM])\s*\(([^)\n]{1,12})\)\s*다/);
    if (!m) return null;
    const p = paths(input, dir);
    const state = readJson(session) || {};
    const role = marker(p) || state.role || m[1]; // 표식이 우선하고, 한 번 등록된 역할은 다른 선언으로 바뀌지 않는다
    writeJson(session, { ...state, role, key: p.key });
    if (role !== 'M' || !fs.existsSync(recordPath(dir))) return null;
    return { hookSpecificOutput: { hookEventName: 'UserPromptSubmit', additionalContext: recovery(p, '역할 시작') } };
  }

  if (isSub(input.agent_type) || input.agent_id) return null;
  // 알림과 기록: 시작 폴더의 표식으로 역할을 정한다(지금 폴더가 어디든 같다). CLI --agent 는 표식과 같은 역할일 때만 주 대화다.
  const start = sessionRole(input.transcript_path, input.cwd || process.cwd());
  const main = !input.agent_type || MAIN_AGENT_ROLE[input.agent_type] === start.role;
  if (main && (start.role === 'M' || RECORDED.includes(start.role))) {
    const recorded = RECORDED.includes(start.role);
    if (event === 'batch' || event === 'stop') {
      const tokens = measure(input.transcript_path);
      if (event === 'stop' && recorded) record(start, tokens === null ? UNMEASURED : tokens);
      if (event === 'stop' && input.stop_hook_active) return null; // 이어 붙인 턴은 다시 막지 않는다. 다음 이벤트에서 알린다
      return notice(event, start.role, tokens, session, dir);
    }
    if (event === 'sessionstart' && RESET_SOURCES.includes(input.source)) {
      if (recorded) record(start, UNMEASURED); // 새 세션·압축·초기화 전의 값은 현재 값이 아니다
      const state = readJson(session);
      if (state && state.noticed) writeJson(session, { ...state, noticed: 0 }); // 압축 뒤에도 25만 이상이면 다시 알린다
    }
  }
  // 아래는 마더의 압축·초기화 복원이다. A·B·C 로 시작한 세션은 마더 폴더로 옮겨도 대상이 아니다.
  if (RECORDED.includes(start.role) || (event !== 'precompact' && event !== 'sessionstart')) return null;
  if (event === 'sessionstart' && input.source !== 'compact' && input.source !== 'clear') return null;
  const p = paths(input, dir);
  const state = readJson(session) || {};
  const role = roleOf(input, p, state);
  if (role !== 'M') return null;

  if (event === 'precompact') {
    writeJson(snapshotPath(p), {
      at: new Date().toISOString(),
      trigger: input.trigger,
      branch: git(p.cwd, 'symbolic-ref', '--short', 'HEAD'),
      head: git(p.cwd, 'rev-parse', '--short', 'HEAD'),
      dirty: git(p.cwd, 'status', '--porcelain').split('\n').filter(Boolean),
    });
    return null;
  }
  writeJson(session, { ...state, role, key: p.key });
  return { hookSpecificOutput: { hookEventName: 'SessionStart', additionalContext: recovery(p, input.source === 'compact' ? '압축 직후' : '초기화 직후') } };
}

if (require.main === module) {
  try {
    const out = handle(process.argv[2], JSON.parse(fs.readFileSync(0, 'utf8').replace(/^﻿/, '')));
    if (out) process.stdout.write(JSON.stringify(out));
  } catch (e) {
    process.stderr.write(`context.js: 처리하지 못해 아무 동작 없이 통과한다 (${e.message})\n`);
  }
}

module.exports = { handle, measure };
