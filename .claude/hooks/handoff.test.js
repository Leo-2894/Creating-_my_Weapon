#!/usr/bin/env node
// handoff.js 검사(Issue #50 LP-01·02). 만든 세션 기록만 쓴다. 실제 기록의 항목 모양(turnOrigin, isMeta, isCompactSummary, tool_use/tool_result)을 흉내 낸다.
'use strict';
const assert = require('assert');
const fs = require('fs');
const os = require('os');
const path = require('path');
const { execFileSync } = require('child_process');
const { handle } = require('./handoff.js');

let count = 0;
const ok = (value, name) => { count++; assert.ok(value, name); };

const root = fs.mkdtempSync(path.join(os.tmpdir(), 'handoff-'));
const folder = (role) => {
  const dir = path.join(root, role || 'none', 'repo');
  fs.mkdirSync(path.join(dir, '.git'), { recursive: true });
  fs.mkdirSync(path.join(dir, '.claude'), { recursive: true });
  if (role) fs.writeFileSync(path.join(dir, '.claude', 'session-role'), `${role}\n`);
  return dir;
};
const dirs = { A: folder('A'), B: folder('B'), M: folder('M'), C: folder('C'), none: folder('') };
const outside = path.join(root, 'eval', 'repo'); // B 가 평가용 worktree 로 옮겨 간 경우(표식 없음)
fs.mkdirSync(path.join(outside, '.git'), { recursive: true });

// ---- 기록 항목 ----
let seq = 0;
const prompt = (extra = {}) => ({ type: 'user', isSidechain: false, turnOrigin: 'peer', isMeta: true, message: { role: 'user', content: '배정' }, ...extra });
const call = (name, input, extra = {}) => ({ type: 'assistant', isSidechain: false, message: { role: 'assistant', content: [{ type: 'tool_use', id: `t${++seq}`, name, input }] }, ...extra });
const result = (use, content = 'ok', isError, extra = {}) => ({ type: 'user', isSidechain: false, toolUseResult: {}, message: { role: 'user', content: [{ type: 'tool_result', tool_use_id: use.message.content[0].id, content, ...(isError === undefined ? {} : { is_error: isError }) }] }, ...extra });
const done = (name, input, content, isError) => { const u = call(name, input); return [u, result(u, content, isError)]; };
const post = (command = 'cd x && gh pr comment 49 --body-file f', content = 'https://github.com/o/r/pull/49#issuecomment-1', isError, tool = 'Bash') => done(tool, { command }, content, isError);
const send = (isError, content = '{"success":true,"message":"delivered"}', tool = 'SendMessage') => done(tool, { to: 'local_x', message: '[개발 완료]' }, content, isError);
const text = () => ({ type: 'assistant', isSidechain: false, message: { role: 'assistant', content: [{ type: 'text', text: '끝' }] } });

let files = 0;
const write = (entries) => {
  const file = path.join(root, `t${++files}.jsonl`);
  fs.writeFileSync(file, entries.flat().map((e) => (typeof e === 'string' ? e : JSON.stringify(e))).join('\n') + '\n');
  return file;
};
const stop = (entries, { role = 'A', ...input } = {}) => handle({ transcript_path: write(entries), cwd: dirs[role], stop_hook_active: false, ...input });
const blocked = (out) => !!out && out.decision === 'block';

// ---- LP-01 ----
for (const role of ['A', 'B']) {
  const out = stop([prompt(), post(), text()], { role });
  ok(blocked(out) && /SendMessage/.test(out.reason) && /마더/.test(out.reason), `${role}: 게시 뒤 전송 없음`);
  ok(!stop([prompt(), post(), send(), text()], { role }), `${role}: 게시 뒤 전송`);
  ok(blocked(stop([prompt(), send(), post(), text()], { role })), `${role}: 게시 앞의 전송만`);
}
ok(blocked(stop([prompt(), post(), send(), post(), text()])), '마지막 게시 뒤에 전송이 없다');
{ const p = post(), q = send(); ok(!stop([prompt(), p, q, p[0], p[1], text()]), '같은 게시가 두 번 기록돼도 순서는 처음 것'); }
ok(blocked(stop([prompt(), post('gh pr create --base develop --head x --title t')])), 'gh pr create');
ok(blocked(stop([prompt(), post('git push\ngh pr comment 1 -b x', undefined, undefined, 'PowerShell')])), 'PowerShell, 줄바꿈 뒤');
ok(!stop([prompt(), post(), send(undefined, 'ok', 'mcp__ccd_session_mgmt__send_message')]), 'send_message 도 전송');
ok(!stop([prompt(), post(), send(false, [{ type: 'text', text: '{"success":true}' }])]), '배열 형식 결과');
// 실패한 게시는 대상이 아니고, 실패한 전송은 전송이 아니다
ok(!stop([prompt(), post(undefined, 'Exit code 1', true), text()]), '실패한 게시');
ok(blocked(stop([prompt(), post(), post(undefined, 'Exit code 1', true)])), '성공한 게시 뒤 실패한 게시: 성공한 것이 남는다');
ok(blocked(stop([prompt(), post(), send(true, 'The user denied this tool call')])), '거부된 전송');
ok(blocked(stop([prompt(), post(), send(false, '{"success":false,"message":"no such session"}')])), '실패를 돌려준 전송');
ok(blocked(stop([prompt(), post(), [call('SendMessage')]])), '결과가 없는 전송');
ok(!stop([prompt(), [call('Bash', { command: 'gh pr comment 1 -b x' })]]), '결과가 없는 게시');
// 게시가 아닌 명령
for (const command of ['grep -n "gh pr comment" docs', 'echo "gh pr create"', 'gh pr view 49 --json comments', 'gh pr list', 'gh issue comment 1 -b x', 'git log --grep="gh pr comment"'])
  ok(!stop([prompt(), post(command, 'text')]), `게시가 아니다: ${command}`);
ok(!stop([prompt(), done('Read', { file_path: 'gh pr comment' })]), '다른 도구');
// 따옴표·heredoc·here-string·주석 안의 문구는 앞에 |, ;, (, &, 줄바꿈이 있어도 게시가 아니다(PR #51 R1-1)
const notPost = [
  'grep -nE "merge|gh pr comment" docs', "grep -nE 'merge|gh pr create' docs", 'echo "끝나면; gh pr comment 1 -b x"', 'git commit -m "규칙 (gh pr comment) 정리"', 'printf "a & gh pr create"',
  "cat > a.py <<'EOF'\n# (gh pr comment·create)\ngh pr comment 1\nEOF\necho done", 'cat <<EOF > note.md\n마지막에 올린다:\ngh pr create --title t\nEOF', "cat <<-'END'\n\tgh pr comment 2\n\tEND",
  'node -e "run(\'x\'); gh pr comment"', "echo 'a' # ; gh pr comment 1", '# gh pr create 는 나중에\nls', 'gh pr comment --help', 'gh pr create -h', 'echo "\\"; gh pr comment 1; \\""', 'echo "$HOME; gh pr comment 1"',
];
for (const command of notPost) ok(!stop([prompt(), post(command, 'text')]), `게시가 아니다: ${command}`);
for (const command of ["$body = @'\ngh pr comment 1\n'@\n$body", '$m = @"\n설명 | gh pr create\n"@', 'Write-Output \'a; gh pr comment 1\'', 'Write-Output "x`"; gh pr comment 1"', '<# gh pr comment 1\ngh pr create #>\nGet-Date'])
  ok(!stop([prompt(), post(command, 'text', undefined, 'PowerShell')]), `게시가 아니다(PowerShell): ${command}`);
// 실제 게시는 계속 잡는다
const isPost = [
  'URL=$(gh pr comment 1 -b x)', 'URL="$(gh pr create --title t --body b)"', 'echo "결과: $(gh pr comment 1 -F f)"', 'cd x && gh pr comment 1 -b x', 'git push; gh pr create -t t', 'git push\ngh pr comment 1 -b x',
  'gh pr comment 1 -b "a; b (c)"', "cat > f <<'EOF'\n본문 'x'\nEOF\ngh pr comment 1 -F f", 'x=$(echo "(") ; gh pr comment 1', "echo 'a' && gh pr comment 1 -b x # 끝", 'X=`gh pr comment 1 -b x`', '(cd y; gh pr comment 1 -b x)', 'gh pr comment 1 -b x | tail -1',
  'echo $((1<<2))\ngh pr comment 1 -b x', 'n=${#x}; gh pr comment 1 -b x', 'cat <<<"gh" ; gh pr comment 1 -b x', "cat <<\\EOF > f\ngh\nEOF\ngh pr create -t t", 'gh pr comment 1 -b x\ngh pr comment --help', 'echo \\"; gh pr comment 1 -b x',
];
ok(!stop([prompt(), post('echo done\\; gh pr comment 1', 'text')]), '게시가 아니다: 이스케이프한 ;');
for (const command of isPost) ok(blocked(stop([prompt(), post(command)])), `게시다: ${command}`);
for (const command of ['& gh.exe pr comment 1 -b x', "$m = @'\n본문 \" '\n'@\ngh pr create -b $m", 'git push; if ($?) { gh pr comment 1 -b x }', '$u = "$(gh pr create -t t)"'])
  ok(blocked(stop([prompt(), post(command, undefined, undefined, 'PowerShell')])), `게시다(PowerShell): ${command}`);
ok(blocked(stop([prompt(), post(), done('Bash', { command: 'ls' }), done('Read', { file_path: 'x' }), done('mcp__x__other', {}), text()])), '게시 뒤 다른 도구만 부르면 차단');

// ---- PR #51 O-12: 드문 형태의 게시도 놓치지 않는다 ----
for (const command of [
  'gh pr comment 1 -b "$(du -h dist | tail -1)"', 'gh pr comment 1 -b "$(grep -h TODO f)"', 'gh pr create -t t -b $(grep -h TODO f)', 'gh pr comment 1 -b "`grep -h TODO f`"',
  'x=$((n << shift))\ngh pr comment 1 -b x', 'echo "$((n << shift))"\ngh pr comment 1 -b x', '(( n = n << shift ))\ngh pr comment 1 -b x',
  'x=$(cat <<EOF\nbody\nEOF)\ngh pr comment 1 -b "$x"', 'x="$(cat <<-EOF\n\tbody\n\tEOF)"; gh pr comment 1 -b "$x"',
  "echo $'a\\'b'; gh pr comment 1 -b x", "bash <<'EOF'\ngh pr comment 1 -b x\nEOF", 'cd y && sh -s <<EOF\necho a\ngh pr create -t t\nEOF', '/bin/bash <<EOF\ngh pr comment 1\nEOF',
  "echo it's\ngh pr comment 1 -b x", // 해석이 닫히지 않으면 원문으로 본다
]) ok(blocked(stop([prompt(), post(command)])), `게시다(O-12): ${command}`);
for (const command of [
  "& {# don't\ngh pr comment 1 -b x\n}", '$a = “it\'s”; gh pr comment 1 -b x', 'Write-Output ‘a’’b’; gh pr create -t t', "$m = @' \ndon't\n'@\ngh pr create -b $m", '$m = @"\t\n"\n"@\ngh pr comment 1 -b $m',
]) ok(blocked(stop([prompt(), post(command, undefined, undefined, 'PowerShell')])), `게시다(O-12, PowerShell): ${command}`);
// 고친 해석에서도 본문의 문구는 게시가 아니다
for (const command of ["cat <<'EOF'\nbash <<X\ngh pr comment 1\nEOF", 'x=$(cat <<EOF\ngh pr comment 1\nEOF)\necho "$x"', "echo $'; gh pr comment 1'", "bash <<'EOF'\necho 'gh pr comment 1'\nEOF",
  'x=$((n << shift)); echo "; gh pr comment 1"', "echo $'a\\'b' \"; gh pr comment 1\"", 'cat > run.sh <<EOF\ngh pr comment 1\nEOF', 'cat docs/sh <<EOF\ngh pr comment 1\nEOF'])
  ok(!stop([prompt(), post(command, 'text')]), `게시가 아니다: ${command}`);
for (const command of ['Write-Output “a; gh pr comment 1”', "& {# don't\n}\nWrite-Output '; gh pr comment 1'", "$m = @' \nit's; gh pr comment 1\n'@"])
  ok(!stop([prompt(), post(command, 'text', undefined, 'PowerShell')]), `게시가 아니다(O-12, PowerShell): ${command}`);

// ---- PR #51 O-14: 해석의 가지마다 게시를 놓치거나 거짓으로 막으면 드러난다 ----
ok(blocked(stop([prompt(), post("# 메모\ngh pr comment 1 -b x")])) && blocked(stop([prompt(), post('# 메모\ngh pr comment 1 -b x', undefined, undefined, 'PowerShell')])), '주석 다음 줄의 게시');
ok(blocked(stop([prompt(), post('echo "결과: `gh pr comment 1 -b x`"')])), '큰따옴표 안의 역따옴표');
ok(blocked(stop([prompt(), post('cat <<-EOF\n\tbody\n\tEOF\ngh pr comment 1 -b x')])), '탭 heredoc 뒤의 게시');
ok(!stop([prompt(), post('cat <<-EOF\n\tgh pr comment 1\n\tEOF\necho done', 'text')]), '탭 heredoc 끝을 찾으면 본문은 게시가 아니다');
ok(blocked(stop([prompt(), post('x="$( (cd y && echo z); gh pr comment 1 -b x )"')])), '치환 안의 괄호 깊이');

// ---- Issue #54 CTX-01: 컨텍스트 알림 전송은 결과 전달이 아니다 ----
const noticeSend = (message, tool = 'SendMessage') => done(tool, { to: 'local_x', message }, '{"success":true}');
for (const message of ['[컨텍스트 알림] A 262134 토큰, 2026-11-29T05:12:00.000Z', '\n [컨텍스트 알림] B 362134 토큰']) {
  ok(blocked(stop([prompt(), post(), noticeSend(message), text()])), `알림만 보냈다: ${message}`);
  ok(blocked(stop([prompt(), post(), noticeSend(message, 'mcp__ccd_session_mgmt__send_message')])), `알림만 보냈다(send_message): ${message}`);
  ok(!stop([prompt(), post(), noticeSend(message), send(), text()]), '알림 뒤에 결과도 보냈다');
  ok(!stop([prompt(), post(), send(), noticeSend(message)]), '결과 뒤에 알림');
  ok(!stop([prompt(), noticeSend(message), text()]), '게시 없이 알림만 보낸 턴은 막지 않는다');
}
ok(!stop([prompt(), post(), noticeSend('[개발 완료] Issue #54. 참고: [컨텍스트 알림]은 따로 보냈다')]), '말머리가 아니면 결과 전송이다');

// ---- LP-02 ----
const unsent = () => [prompt(), post()];
ok(!stop(unsent(), { stop_hook_active: true }), 'stop_hook_active');
for (const role of ['M', 'C', 'none']) ok(!stop(unsent(), { role }), `표식 ${role}`);
ok(!stop(unsent(), { agent_type: 'general-purpose' }) && !stop(unsent(), { agent_id: 'a1', agent_type: 'Explore' }), '하위 에이전트');
ok(!stop(unsent(), { agent_type: 'planner' }) && !stop(unsent(), { agent_type: 'mother' }), 'CLI 마더·C');
{ const u = call('Bash', { command: 'gh pr comment 1 -b x' }, { isSidechain: true }); ok(!stop([prompt(), u, result(u, 'ok', undefined, { isSidechain: true }), text()]), '곁가지(서브에이전트) 항목의 게시는 세지 않는다'); }
ok(!handle({ transcript_path: path.join(root, 'missing.jsonl'), cwd: dirs.A }), '없는 기록');
ok(!handle({ cwd: dirs.A }), '기록 경로 없음');
ok(!stop(['{broken', 'also broken']), '해석할 수 없는 기록');
ok(blocked(stop(['{broken', prompt(), post()])), '깨진 줄은 건너뛴다');
ok(!stop([prompt(), text()]), '게시가 없는 턴');
ok(!stop([prompt(), post(), prompt({ turnOrigin: 'task_notification', isMeta: false }), text()]), '앞 턴의 게시는 다시 묻지 않는다');
ok(!stop([prompt(), post(), prompt({ turnOrigin: 'human', isMeta: false }), done('Bash', { command: 'ls' })]), '다음 턴에 게시가 없다');
// 턴 중간에 끼어드는 항목은 턴의 시작이 아니다
const meta = { type: 'user', isSidechain: false, isMeta: true, message: { role: 'user', content: [{ type: 'text', text: '<system-reminder>' }] } };
const summary = { type: 'user', isSidechain: false, turnOrigin: 'peer', isCompactSummary: true, message: { role: 'user', content: '요약' } };
ok(blocked(stop([prompt(), post(), meta, summary, text()])), '안내·압축 요약 뒤에도 같은 턴');
// turnOrigin 이 없는 기록(다른 실행 방식): 도구 결과가 아닌 사용자 글이 턴의 시작
const plain = { type: 'user', isSidechain: false, message: { role: 'user', content: '해 줘' } };
ok(blocked(stop([plain, post()])) && !stop([plain, post(), plain, text()]), 'turnOrigin 없는 기록');
// 작업 폴더를 옮긴 세션: 기록의 처음 작업 폴더 표식을 본다
ok(blocked(handle({ transcript_path: write([prompt({ cwd: dirs.B }), post()]), cwd: outside })), '평가용 폴더로 옮겨도 B');
ok(!handle({ transcript_path: write([prompt({ cwd: dirs.M }), post()]), cwd: outside }), '처음 폴더가 M');
ok(!handle({ transcript_path: write([prompt({ cwd: outside }), post()]), cwd: outside }), '표식이 어디에도 없다');
// PR #51 O-1: 지금 폴더가 다른 역할의 폴더여도 시작 폴더의 역할로 판단한다
const from = (start, now) => handle({ transcript_path: write([{ type: 'queue-operation' }, prompt({ cwd: dirs[start] }), post()]), cwd: dirs[now] });
for (const role of ['A', 'B']) for (const now of ['M', 'C', 'none']) ok(blocked(from(role, now)), `시작 ${role}, 지금 ${now}`);
for (const start of ['M', 'C', 'none']) for (const now of ['A', 'B']) ok(!from(start, now), `시작 ${start}, 지금 ${now}`);

// ---- 명령으로 실행: 오류가 세션을 가두지 않는다 ----
const cli = (stdin) => execFileSync(process.execPath, [path.join(__dirname, 'handoff.js')], { input: stdin, encoding: 'utf8', env: { ...process.env, CLAUDE_PROJECT_DIR: dirs.A } });
ok(JSON.parse(cli(JSON.stringify({ transcript_path: write(unsent()), cwd: dirs.A }))).decision === 'block', '실행: 막음');
ok(cli('\uFEFF' + JSON.stringify({ transcript_path: write([prompt(), post(), send()]), cwd: dirs.A })) === '', '실행: 통과(BOM)');
for (const bad of ['', 'not json', 'null', '[]', JSON.stringify({ transcript_path: root, cwd: dirs.A }), JSON.stringify({ transcript_path: 5, cwd: 7 })]) ok(cli(bad) === '', `실행: 이상한 입력 ${bad.slice(0, 20)}`);

fs.rmSync(root, { recursive: true, force: true });
console.log(`handoff.test.js: 단언 ${count}개 통과`);
