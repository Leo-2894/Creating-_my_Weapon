#!/usr/bin/env node
// PreToolUse 가드. 막는 것: (1) main·develop으로의 push와 강제 push, (2) --match-head-commit 없는
// gh pr merge와 gh api 머지, (3) 사용자 승인 기록이 없는 develop·main 대상 머지, 마더의 주 대화가 아닌 주체의 머지,
// (4) A 개발 세션의 주 대화가 아닌 주체의 저장소 파일 편집(C의 주 대화가 docs/product/spec.md 한 파일을 고치는 것만 예외), (5) a-worker·b-evaluator를 서브에이전트로 띄우는 것.
// 승인 기록은 사용자가 마더 세션에 "승인"을 입력할 때 프롬프트 제출 훅(node guard.js prompt)이 남긴다.
// shortcut: 명령 문자열 검사라 스크립트 파일·별칭·인코딩된 명령·다른 클라이언트를 통한 실행은 보지 못하고,
// 입력을 해석하지 못하면 판정 없이 통과시킨다. GitHub 브랜치 보호를 쓸 수 있게 되면 그쪽을 기준으로 삼는다
// (한계 전체는 docs/operations/harness.md).
'use strict';
const fs = require('fs');
const os = require('os');
const path = require('path');
const { execFileSync } = require('child_process');

const PROTECTED = new Set(['main', 'develop']);
const NO_PROMPT_MODES = new Set(['bypassPermissions', 'dontAsk']);
// 프롬프트 전체가 승인 한 줄일 때만 승인이다. 문서나 전달 메시지 속의 문구, 부정문, 질문은 승인이 아니다.
// 받는 형태: "승인", "승인해", "승인합니다", "머지 승인", "PR 9 승인", "PR #9 abc1234 승인".
const APPROVAL = /^\s*(?:PR\s*#?\s*(\d+)\s*)?(?:([0-9a-f]{7,40})\s+)?(?:머지\s*)?승인(?:합니다|할게요?|해요?|한다|함)?[.!]?\s*$/i;
const LEADING_REMINDERS = /^(?:\s*<system-reminder>[\s\S]*?<\/system-reminder>)+/;
// 짧은 옵션 묶음(-dt)은 값을 받는 옵션으로 끝나면 다음 낱말이 그 값이다 (PR #6 R3-1).
const VALUE_OPT = /^(-[A-Za-z]*[RbFtA]|--repo|--match-head-commit|--body|--body-file|--subject|--author-email)$/;
const REPO_OPT = /^(-[A-Za-z]*R|--repo)=?/; // 묶음 끝의 -R도 저장소 옵션이다 (PR #6 R4-2)
const stateDir = () => path.join(process.env.CLAUDE_PROJECT_DIR || process.cwd(), '.claude', 'session-state');
const approvalFile = (pr) => path.join(stateDir(), `merge-approval-${pr}.json`);
// 마더가 승인을 요청하면서 사용자에게 표시한 대상({pr, sha, base})을 적어 두는 파일이다.
const requestFile = () => path.join(stateDir(), 'approval-request.json');

const out = (permissionDecision, permissionDecisionReason) => ({ permissionDecision, permissionDecisionReason });
const deny = (reason) => out('deny', reason);
const same = (a, b) => !!a && !!b && (a.startsWith(b) || b.startsWith(a));

function git(cwd, ...args) {
  try {
    return execFileSync('git', ['-C', cwd, ...args], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] }).trim();
  } catch {
    return '';
  }
}

// 인자 없는 push가 향할 브랜치. 업스트림이 없으면 현재 브랜치 이름으로 본다.
const pushTarget = (cwd) => git(cwd, 'rev-parse', '--abbrev-ref', '@{push}').replace(/^[^/]+\//, '') || currentBranch(cwd);
const currentBranch = (cwd) => git(cwd, 'symbolic-ref', '--short', 'HEAD');

// 역할: M 마더, A 개발, B 평가, C 기획. 넷 다 상시 세션이고 작업 폴더 루트의 .claude/session-role 파일이
// 표식이다(마더는 기준 폴더, A·B·C는 자기 worktree). CLI의 --agent로 띄운 마더·C는 에이전트 이름으로 본다.
// 세션이 띄운 서브에이전트는 그 세션의 작업 폴더에서 돌아 표식이 같고, 훅 입력의 agent_type으로 구분한다.
// a-worker.md, b-evaluator.md는 A·B 세션이 읽는 역할 파일이다. 서브에이전트로 띄우지 않는다.
const WORKER = 'a-worker';
const EVALUATOR = 'b-evaluator';
const MAIN_AGENT_ROLE = { mother: 'M', planner: 'C' };
// 서브에이전트: agent_type이 있고 주 대화 역할 이름이 아닌 것(일반·리뷰 에이전트 포함).
const isSub = (agentType) => !!agentType && !MAIN_AGENT_ROLE[agentType];
function sessionRole(cwd, agentType) {
  if (MAIN_AGENT_ROLE[agentType]) return MAIN_AGENT_ROLE[agentType];
  for (let dir = path.resolve(cwd); ; dir = path.dirname(dir)) {
    if (fs.existsSync(path.join(dir, '.git'))) {
      try {
        return fs.readFileSync(path.join(dir, '.claude', 'session-role'), 'utf8').trim().toUpperCase();
      } catch {
        return '';
      }
    }
    if (path.dirname(dir) === dir) return '';
  }
}

// 작업 폴더가 속한 저장소(worktree) 루트. .git이 없으면 작업 폴더 자체다.
function repoRoot(cwd) {
  for (let dir = path.resolve(cwd); ; dir = path.dirname(dir)) {
    if (fs.existsSync(path.join(dir, '.git'))) return dir;
    if (path.dirname(dir) === dir) return path.resolve(cwd);
  }
}

// 따옴표 안의 문장(커밋 메시지, 댓글 본문)을 명령으로 오인하지 않게 한다.
function stripQuoted(cmd) {
  return cmd
    .replace(/<<-?\s*(['"]?)(\w+)\1[\s\S]*?\n\s*\2\b/g, ' ')
    .replace(/@(['"])[\s\S]*?\n\1@/g, ' ')
    .replace(/(["'])((?:\\.|(?!\1)[^\\])*)\1/g, (_, q, body) => (/\s/.test(body) ? '""' : body))
    .replace(/[()`{}]/g, ' ');
}

// 중첩 셸(bash -c "...", powershell -Command "...", cmd /c "...")은 따옴표 본문도 명령으로 검사한다.
const NESTED_SHELL = /\b(bash|sh|zsh|dash|cmd|powershell|pwsh)(\.exe)?\s[^|;&\n]*?(-[a-z]*c|-Command|\/c)\b/i;
function commandTexts(cmd, depth = 0) {
  const stripped = stripQuoted(cmd);
  const texts = [stripped];
  if (depth < 2 && NESTED_SHELL.test(stripped)) {
    for (const [, , body] of cmd.matchAll(/(["'])((?:\\.|(?!\1)[^\\])*)\1/g)) {
      texts.push(...commandTexts(body.replace(/\\(["'])/g, '$1'), depth + 1));
    }
  }
  return texts;
}

function checkPush(seg, cwd, env) {
  const m = seg.match(/\bgit(?:\.exe)?\b(.*?)\bpush\b(.*)$/s);
  if (!m) return null;
  const dir = (m[1].match(/-C\s+(\S+)/) || [])[1];
  const where = dir ? path.resolve(cwd, dir) : cwd;
  const args = m[2].trim().split(/\s+/).filter(Boolean);
  if (args.some((a) => /^(--force|-f|--force-with-lease(=.*)?|--mirror|--all)$/.test(a) || a.startsWith('+'))) {
    return deny('강제 push와 전체 push(--all, --mirror)는 금지다. 수정 커밋을 추가해 일반 push한다.');
  }
  const refspecs = args.filter((a) => !a.startsWith('-')).slice(1);
  const branch = env.branch || currentBranch;
  const targets = refspecs.length
    ? refspecs.map((r) => r.split(':').pop().replace(/^refs\/heads\//, '')).map((t) => (t === 'HEAD' || t === '@' ? branch(where) : t))
    : [(env.pushTarget || pushTarget)(where)];
  const hit = targets.find((t) => PROTECTED.has(t));
  return hit ? deny(`${hit} 브랜치에는 직접 push하지 않는다. 작업 브랜치를 push하고 PR을 연다.`) : null;
}

const readJson = (file) => {
  try {
    return JSON.parse(fs.readFileSync(file, 'utf8'));
  } catch {
    return null;
  }
};
const readApproval = (pr) => readJson(approvalFile(pr));

// PR의 대상 브랜치나 HEAD를 조회한다. 실패하면 빈 값이고, 대상 브랜치를 알 수 없으면 보호 브랜치로 본다.
function prField(pr, cwd, field, repo) {
  try {
    return execFileSync('gh', ['pr', 'view', String(pr), '--json', field, '-q', `.${field}`, ...(repo ? ['-R', repo] : [])], { cwd, encoding: 'utf8', timeout: 4000, stdio: ['ignore', 'pipe', 'ignore'] }).trim();
  } catch {
    return '';
  }
}

// 사용자가 세션에 직접 입력한 승인만 기록한다 (UserPromptSubmit). 기록은 PR, 제출 SHA, 대상 브랜치, 세션에 묶인다.
// - 번호 없는 "승인"은 마더 세션에서만 받고, 마더가 표시하며 적어 둔 승인 요청(approval-request.json)의 PR에 묶는다.
// - 표시한 뒤 PR의 HEAD나 대상 브랜치가 바뀌었으면 기록하지 않는다.
// - C 세션의 "승인"은 명세 승인이라 기록하지 않는다. 다른 세션의 메시지는 감싸여 들어와 이 형식에 맞지 않는다.
// shortcut: 셸로 기록 파일이나 요청 파일을 직접 쓰는 것은 막지 못한다, GitHub 브랜치 보호를 쓸 수 있게 되면 그쪽으로 옮긴다.
function recordApproval(input, env = {}) {
  // 앱은 사용자 입력 앞에 <system-reminder> 블록을 붙인다(2026-11-14, PR #6 승인 입력에서 확인). 맨 앞의 그 블록만 떼고 본다.
  const m = String(input.prompt || '').replace(LEADING_REMINDERS, '').match(APPROVAL);
  if (!m || !input.session_id) return null;
  const cwd = input.cwd || process.cwd();
  const role = (env.role || sessionRole)(cwd, input.agent_type);
  if (role && role !== 'M') return null;
  const req = (env.request || (() => readJson(requestFile())))();
  if (!m[1] && role !== 'M') return null;
  if (!m[1] && !(req && req.pr)) {
    return '승인 요청 기록이 없어 이 입력을 머지 승인으로 기록하지 않았다. 승인 대상(PR, 제출 SHA, 대상 브랜치)을 사용자에게 표시하고 승인 요청을 기록한 뒤 다시 요청한다.';
  }
  const pr = String(m[1] || req.pr);
  const shown = req && String(req.pr) === pr ? req : null;
  // 마더 세션은 표시한 승인 요청과 같은 PR만 승인으로 기록한다 (PR #10 R1-2).
  if (role === 'M' && !shown) return `PR #${pr} 승인을 기록하지 않았다: 표시한 승인 요청 기록의 PR${req && req.pr ? ` #${req.pr}` : ''}과 다르거나 요청 기록이 없다. 승인 대상을 사용자에게 표시하고 승인 요청을 기록한 뒤 다시 요청한다.`;
  const head = ((env.head || prField)(pr, cwd, 'headRefOid') || '').toLowerCase();
  const base = (env.base || prField)(pr, cwd, 'baseRefName') || '';
  const typed = (m[2] || '').toLowerCase();
  const refuse = (why) => `PR #${pr} 승인을 기록하지 않았다: ${why}. 현재 PR 상태를 다시 확인해 사용자에게 알리고, 새 SHA면 평가를 다시 거친 뒤 승인을 요청한다.`;
  if (typed && head && !same(typed, head)) return refuse(`입력한 SHA ${typed.slice(0, 7)}와 현재 PR HEAD ${head.slice(0, 7)}가 다르다`);
  if (shown && shown.sha && head && !same(String(shown.sha).toLowerCase(), head)) return refuse(`표시한 SHA ${String(shown.sha).slice(0, 7)}와 현재 PR HEAD ${head.slice(0, 7)}가 다르다`);
  if (shown && shown.base && base && shown.base !== base) return refuse(`표시한 대상 브랜치 ${shown.base}와 현재 대상 ${base}가 다르다`);
  const sha = head || typed || (shown && String(shown.sha || '').toLowerCase()) || '';
  const target = base || (shown && shown.base) || '';
  // SHA나 대상 브랜치를 확정하지 못하면 기록하지 않는다. 빈 값 기록은 와일드카드가 된다 (PR #10 R1-1).
  if (!sha || !target) return refuse('PR 상태를 조회하지 못해 제출 SHA나 대상 브랜치를 확정할 수 없다');
  const file = approvalFile(pr);
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, JSON.stringify({ pr: Number(pr), sha, base: target, session_id: input.session_id, at: Date.now() }));
  return `사용자가 PR #${pr}${sha ? `(SHA ${sha.slice(0, 7)})` : ''}${base ? ` → ${base}` : ''} 머지를 승인했고 이 세션에 기록됐다. 승인 문구를 PR 댓글에 인용하고, PR HEAD·대상 브랜치·B의 PASS 판정 SHA를 다시 대조한 뒤 머지한다. SHA나 대상이 바뀌면 이 승인은 적용되지 않는다.`;
}

// raw는 따옴표를 지우기 전 전체 명령이다. GraphQL 변이는 따옴표 안에 있어 raw에서 찾는다.
function checkMerge(seg, mode, raw, input = {}, env = {}) {
  // gh 뒤의 낱말에서 pr과 그 뒤의 merge를 찾는다. 옵션의 표기(-R o/r, -Ro/r, --repo=o/r)와 위치에
  // 의존하지 않기 위해서다 (PR #6 R1-1, R2-1). 그래서 `gh pr list --search merge`처럼 두 낱말이 든
  // 다른 명령도 머지로 보고 막는다. 놓치는 것보다 막는 쪽을 택했다.
  const gh = seg.match(/\bgh(?:\.exe)?\s+(.*)$/s);
  if (!gh) return null;
  const words = gh[1].trim().split(/\s+/);
  if (words.includes('api') && /\/merges?\b|mergePullRequest/.test(raw)) {
    return deny('gh api로 머지하지 않는다. gh pr merge <번호> --merge --match-head-commit <평가한 SHA>를 쓴다.');
  }
  const at = words.indexOf('merge', words.indexOf('pr') + 1);
  if (!words.includes('pr') || at < 0 || words.some((w) => w === '--help' || w === '-h')) return null;
  // gh는 마지막 값을, 이 훅은 첫 값을 쓰므로 여러 개면 승인 SHA 검사를 비켜 간다 (PR #6 R3-2).
  // 역슬래시로 쪼갠 옵션 이름(--match-head-commi\t)도 셸이 풀면 같은 옵션이라 떼고 센다 (PR #6 R4-1).
  if ((seg.replace(/\\/g, '').match(/--match-head-comm/g) || []).length > 1) return deny('--match-head-commit은 한 번만 적는다.');
  const sha = ((seg.match(/--match-head-commit[=\s]+([0-9a-f]{7,40})\b/i) || [])[1] || '').toLowerCase();
  if (!sha) return deny('gh pr merge에는 --match-head-commit <평가한 SHA>가 필요하다.');
  // 머지는 마더의 주 대화만 한다. 역할 표식이 없는 세션(구조 밖)의 주 대화는 아래 승인 검사만 받는다.
  const { role, agent } = env.who || {};
  if (isSub(agent) || (role && role !== 'M')) {
    return deny('PR 머지는 마더 세션의 주 대화만 한다. A·B·C 세션과 서브에이전트는 머지하지 않는다.');
  }
  const repoAt = words.findIndex((w) => REPO_OPT.test(w));
  const repo = repoAt < 0 ? '' : words[repoAt].replace(REPO_OPT, '') || words[repoAt + 1] || '';
  // PR 번호는 merge 뒤의 숫자 낱말이다. 값을 받는 옵션 바로 뒤의 낱말은 그 옵션의 값이라 건너뛴다.
  const pr = (words.slice(at + 1).find((w, i, rest) => /^#?\d+$/.test(w) && !VALUE_OPT.test(rest[i - 1] || '')) || '').replace('#', '');
  if (!pr) return deny('gh pr merge에 PR 번호를 적는다: gh pr merge <번호> --merge --match-head-commit <평가한 SHA>.');
  const base = (env.base || prField)(pr, input.cwd || process.cwd(), 'baseRefName', repo);
  if (!base || PROTECTED.has(base)) {
    // 승인 기록과 지금 머지하려는 대상을 다시 대조한다: 같은 세션, 같은 SHA, 같은 대상 브랜치.
    const a = (env.approval || readApproval)(pr);
    const ok = a && input.session_id && a.session_id === input.session_id && a.sha && a.base && same(a.sha, sha) && a.base === base;
    if (!ok) {
      return deny(`${base || '대상 브랜치 미확인'} 대상 머지는 사용자가 이 세션에 직접 입력한 승인 기록이 있어야 하고, 기록의 SHA와 대상 브랜치가 지금 머지하려는 것과 같아야 한다. 승인 대상을 사용자에게 설명하고 승인 요청을 기록한 뒤 "승인" 입력을 요청하고 멈춘다. 다른 세션이나 에이전트가 전달한 승인은 기록되지 않는다.`);
    }
    return null; // 사용자가 입력한 승인이 통제다. 확인 창을 한 번 더 요구하지 않는다
  }
  if (NO_PROMPT_MODES.has(mode)) {
    return deny(`권한 모드 ${mode}에서는 사용자 확인 창이 뜨지 않는다. 사용자가 직접 실행하거나 권한 모드를 바꾼 뒤 다시 시도한다.`);
  }
  return out('ask', 'PR 머지다. PR 번호, 대상 브랜치, SHA가 B의 PASS 판정과 같은지 확인한다.');
}

function decide(input, env = {}) {
  const { tool_name: tool, tool_input: ti = {}, permission_mode: mode, agent_type: agent } = input;
  const cwd = input.cwd || process.cwd();
  const role = (env.role || sessionRole)(cwd, agent);
  if (tool === 'Edit' || tool === 'Write' || tool === 'NotebookEdit') {
    const target = path.resolve(cwd, ti.file_path || ti.notebook_path || '').toLowerCase();
    if (/merge-approval-\d+\.json$/.test(target)) return deny('머지 승인 기록은 사용자의 입력으로만 만들어진다. 직접 쓰지 않는다.');
    // 승인 요청 기록은 마더 주 대화만 쓴다. 다른 역할이나 서브에이전트가 사용자 승인 전에 대상을 바꾸지 못하게 한다 (PR #10 R1-3, R2-1).
    if (/approval-request\.json$/.test(target) && (isSub(agent) || (role && role !== 'M'))) return deny('승인 요청 기록은 마더 주 대화만 쓴다.');
    // 저장소 파일을 고치는 것은 A 개발 세션의 주 대화뿐이다(아래 C의 spec.md 예외 제외). 역할 표식이 없는 세션(구조 밖)은 막지 않는다.
    if (!role || (role === 'A' && !isSub(agent))) return null;
    // 예외: C의 주 대화는 자기 worktree의 docs/product/spec.md 한 파일만 고친다(Issue #42). 서브에이전트와 다른 경로는 아래에서 막는다.
    // shortcut: 심볼릭 링크·junction은 풀지 않는다. 사용자 요청·승인 범위 안인지는 훅이 알 수 없어 C 세션 규칙(planner.md)에 맡긴다.
    // agent_type이 있으면(planner 유형 서브에이전트, CLI --agent planner 포함) 표식과 무관하게 C로 보이므로 구분하지 못해 열지 않는다(PR #43 R1-1).
    if (role === 'C' && !agent && target === path.join(repoRoot(cwd), 'docs', 'product', 'spec.md').toLowerCase()) return null;
    const state = path.join(process.env.CLAUDE_PROJECT_DIR || cwd, '.claude', 'session-state');
    const free = [input.scratchpad_dir, os.tmpdir(), state].filter(Boolean).map((d) => path.resolve(d).toLowerCase());
    if (free.some((d) => target === d || target.startsWith(d + path.sep))) return null;
    return deny(`세션 ${role}${isSub(agent) ? '의 서브에이전트' : ''}는 저장소 파일을 수정하지 않는다. 수정은 A 개발 세션의 주 대화가 한다. 임시 파일은 스크래치패드나 .claude/session-state에 쓴다.`);
  }
  if (tool === 'Agent' || tool === 'Task') {
    // A·B는 상시 세션이다. 역할 파일 이름으로 서브에이전트를 띄우면 역할 구분이 흐려지므로 누구에게도 허용하지 않는다.
    const sub = ti.subagent_type || '';
    if (sub === WORKER || sub === EVALUATOR) {
      return deny(`${sub}는 서브에이전트로 띄우지 않는다. A·B는 상시 세션이다. 그 세션 식별자로 메시지를 보낸다.`);
    }
    // planner·mother 유형은 훅이 표식과 무관하게 C·M으로 보므로 서브에이전트로도 띄우지 않는다(settings.json 권한 규칙과 같은 방향, PR #43 R1-1).
    if (sub === 'planner' || sub === 'mother') {
      return deny(`${sub}는 서브에이전트로 띄우지 않는다. C·마더는 상시 세션이다.`);
    }
    return null;
  }
  if (tool !== 'Bash' && tool !== 'PowerShell') return null;
  const raw = String(ti.command || '');
  for (const text of commandTexts(raw)) {
    for (const seg of text.split(/&&|\|\||[;|\n]/)) {
      const decision = checkPush(seg, cwd, env) || checkMerge(seg, mode, raw, input, { ...env, who: { role, agent } });
      if (decision) return decision;
    }
  }
  return null;
}

if (require.main === module) {
  try {
    const input = JSON.parse(fs.readFileSync(0, 'utf8').replace(/^﻿/, ''));
    if (process.argv[2] === 'prompt') {
      const additionalContext = recordApproval(input);
      if (additionalContext) process.stdout.write(JSON.stringify({ hookSpecificOutput: { hookEventName: 'UserPromptSubmit', additionalContext } }));
    } else {
      const decision = decide(input);
      if (decision) process.stdout.write(JSON.stringify({ hookSpecificOutput: { hookEventName: 'PreToolUse', ...decision } }));
    }
  } catch (e) {
    process.stderr.write(`guard.js: 입력을 처리하지 못해 판정 없이 통과시킨다 (${e.message})\n`);
  }
}

module.exports = { decide, recordApproval };
