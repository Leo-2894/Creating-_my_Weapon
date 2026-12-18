// 저장소 안 마크다운의 상대 링크가 실제 파일을 가리키는지 검사한다. 실행: node tools/check-links.js
// shortcut: 파일 존재만 본다. #앵커와 외부 URL은 확인하지 않는다. 문서가 많아져 앵커 오류가 잦으면 넓힌다.
'use strict';
const fs = require('fs');
const path = require('path');
const { execFileSync } = require('child_process');

const root = execFileSync('git', ['rev-parse', '--show-toplevel'], { encoding: 'utf8' }).trim();
const files = execFileSync('git', ['-C', root, 'ls-files', '--cached', '--others', '--exclude-standard', '*.md'], { encoding: 'utf8' })
  .split('\n')
  .filter(Boolean);

const broken = [];
for (const file of files) {
  // 원본을 그대로 보존하는 외부 스킬 문서는 링크 형식이 달라 제외한다.
  if (file.startsWith('.claude/skills/')) continue;
  const text = fs.readFileSync(path.join(root, file), 'utf8').replace(/```[\s\S]*?```/g, '');
  for (const [, target] of text.matchAll(/\]\(([^)\s]+)\)/g)) {
    if (/^(https?:|mailto:|#)/.test(target)) continue;
    const rel = decodeURIComponent(target.split('#')[0]).replace(/:\d+$/, '');
    if (!fs.existsSync(path.resolve(root, path.dirname(file), rel))) broken.push(`${file}: ${target}`);
  }
}

if (broken.length) {
  console.error(`깨진 링크 ${broken.length}개\n${broken.join('\n')}`);
  process.exit(1);
}
console.log(`check-links: 마크다운 ${files.length}개, 깨진 링크 없음`);
