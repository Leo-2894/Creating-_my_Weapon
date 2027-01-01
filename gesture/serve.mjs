// 시험 페이지를 이 PC에만 열고, 손 기록을 이 폴더의 private/gesture/에만 저장한다. 실행: node gesture/serve.mjs
import { constants } from 'node:fs';
import { appendFile, mkdir, readFile, writeFile } from 'node:fs/promises';
import { createServer } from 'node:http';
import { extname, join, sep } from 'node:path';
import { fileURLToPath } from 'node:url';

const PORT = 8890;
const ROOT = fileURLToPath(new URL('..', import.meta.url));
const SHOWN = [join(ROOT, 'gesture') + sep, join(ROOT, 'models', 'gesture') + sep]; // 이 두 폴더만 보여 준다. private/는 읽어 갈 수 없다
const TYPES = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.mjs': 'text/javascript', '.wasm': 'application/wasm' };
const BODY_MAX = 1_000_000; // 한 번에 받는 글의 크기. 1초 분량은 약 20KB, 등록한 모션은 수십 KB다

class Refused extends Error {
  constructor(status) { super(`${status}`); this.status = status; }
}

async function readBody(req) {
  const parts = [];
  let size = 0;
  for await (const part of req) {
    size += part.length;
    if (size > BODY_MAX) throw new Refused(413);
    parts.push(part);
  }
  return Buffer.concat(parts);
}

// out: 손 기록을 둘 폴더. 테스트에서만 바꾼다.
export function createPage(out = join(ROOT, 'private', 'gesture')) {
  async function record(req, path) {
    const text = await readBody(req);
    if (path === '/gesture/recording') {
      const name = `hand-${new Date().toISOString().replace(/\D/g, '')}.jsonl`; // 시각은 UTC
      await mkdir(out, { recursive: true });
      await writeFile(join(out, name), text, { flag: 'wx' });
      return { name, path: join(out, name) };
    }
    const name = path.match(/^\/gesture\/recording\/(hand-\d+\.jsonl)$/)?.[1];
    if (!name) throw new Refused(404);
    await appendFile(join(out, name), text, { flag: constants.O_WRONLY | constants.O_APPEND }); // 도중에 지운 파일을 뒷부분만으로 다시 만들지 않는다
    return {};
  }

  async function answer(req, res) {
    // 다른 사이트가 이 PC의 주소로 읽거나 쓰지 못하게 한다.
    const { host, origin } = req.headers;
    const { port } = req.socket.address();
    if (host !== `127.0.0.1:${port}` && host !== `localhost:${port}`) throw new Refused(403);
    const path = decodeURIComponent(new URL(req.url, `http://${host}`).pathname);

    if (req.method === 'POST') {
      if (origin !== `http://${host}`) throw new Refused(403);
      const body = JSON.stringify(await record(req, path));
      res.writeHead(200, { 'Content-Type': 'application/json' }).end(body);
      return;
    }
    if (req.method !== 'GET' && req.method !== 'HEAD') throw new Refused(405);
    const file = join(ROOT, path.endsWith('/') ? `${path}index.html` : path);
    if (!SHOWN.some((folder) => file.startsWith(folder))) throw new Refused(404);
    const body = await readFile(file);
    res.writeHead(200, { 'Content-Type': TYPES[extname(file)] ?? 'application/octet-stream', 'Cache-Control': 'no-store' }).end(body);
  }

  return createServer((req, res) => {
    answer(req, res).catch((e) => {
      const status = e.status ?? (e instanceof URIError ? 400 : req.method === 'POST' ? 500 : 404);
      if (status === 500) console.error(`손 기록을 저장하지 못했습니다: ${e.message}`);
      res.writeHead(status, { Connection: 'close' }).end();
    });
  });
}

if (import.meta.main) { // Node 24.2부터 있다
  const port = Number(process.argv[2] ?? PORT);
  createPage()
    .on('error', (e) => {
      console.error(e.code === 'EADDRINUSE' ? `포트 ${port}를 다른 프로그램이 쓰고 있어 켜지 못했습니다.` : `켜지 못했습니다: ${e.message}`);
      process.exitCode = 1;
    })
    .listen(port, '127.0.0.1', () => console.log(`http://127.0.0.1:${port}/gesture/ 를 Chrome이나 Edge로 여세요. 끝나면 Ctrl+C로 끕니다.`));
}
