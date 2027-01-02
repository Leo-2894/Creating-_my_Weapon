// 페이지를 오래 켜 두면 느려지거나 메모리가 느는지 잰다(LC-143). 진짜 손 찾기 모델, 지어낸 손 그림(가짜 카메라), 화면 없는 Edge를 쓴다.
// 사용자의 카메라, 브라우저, 손 기록은 쓰지 않는다. 결과는 private/longrun/에 남는다.
//   node gesture/longrun.mjs long [분=120] [짝=40]                오래 켠 뒤 새로 연 페이지와 번갈아 잰다
//   node gesture/longrun.mjs effects <옛 폴더> [짝=200]            효과가 쉬지 않고 이어질 때를 옛 페이지와 번갈아 잰다
import { execFile, spawn } from 'node:child_process';
import { appendFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { cpus, tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { promisify } from 'node:util';
import { labelOf } from './motion.mjs';
import { createPage } from './serve.mjs';

const EDGE = 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe';
const OUT = fileURLToPath(new URL('../private/longrun/', import.meta.url));
const SLOW_MS = 200; // 손을 찾은 화면 사이가 이보다 벌어지면 끊긴 것으로 센다
const REGISTER_EVERY = 30; // 분
const PAIR = { calmMs: 1500, settleMs: 500, measureMs: 4000, least: 10 }; // 둘 다 쉼(앞 효과가 끝날 때까지) → 한쪽만 깨움 → 잼
const EFFECT_EVERY = 1450; // 1.4초짜리 효과가 끝나면 바로 다음 것을 누른다

const sleep = (ms) => new Promise((resolve) => { setTimeout(resolve, ms); });
const mean = (list) => list.reduce((a, b) => a + b, 0) / list.length;
const median = (list) => list.toSorted((a, b) => a - b)[list.length >> 1];

// ---- 셈 ----

// finds: [앞 화면과의 간격 ms(모르면 null), 보인 손의 수]. 잇달아 손을 찾은 화면 사이의 간격만 센다. 모자라면 null이다.
export function rateOf(finds) {
  const gaps = finds.filter(([gap, hands], i) => gap !== null && hands && finds[i - 1]?.[1]).map(([gap]) => gap);
  return gaps.length < PAIR.least ? null : 1000 / mean(gaps);
}

// 짝마다의 비율(%)의 평균과 95% 오차 범위
export function spread(ratios) {
  const [n, m] = [ratios.length, mean(ratios)];
  const room = (1.96 + 2.4 / n) * Math.sqrt(ratios.reduce((sum, r) => sum + (r - m) ** 2, 0) / (n - 1) / n);
  return { n, mean: m, low: m - room, high: m + room, median: median(ratios) };
}

// 처음(켠 뒤 5~15분)과 끝(마지막 10분)에 드는 분. 짧게 돌리면 그만큼 줄인다.
export function spansOf(minutes) {
  const size = Math.max(1, Math.min(10, Math.floor(minutes / 3)));
  const skip = Math.min(5, minutes - 2 * size);
  const from = (first) => Array.from({ length: size }, (_, i) => first + i + 1);
  return { early: from(skip), late: from(minutes - size) };
}

// ---- 지어낸 손 영상 ----

const DO_MS = 1200;
const LEAD_MS = 600;
// 오른쪽 손이 제자리에서 얼마나 옮겨 가는가(픽셀). 서로 비슷하면 등록할 때 거절되므로 뚜렷이 다르게 한다: 왼쪽으로 갔다 오기, 원, 위로 두 번
const PATHS = {
  next: (u) => [-70 * (1 - Math.cos(2 * Math.PI * u)), 0],
  chat: (u) => [-70 * Math.sin(Math.PI * (1 - Math.cos(Math.PI * u))), 70 * (Math.cos(Math.PI * (1 - Math.cos(Math.PI * u))) - 1)],
  end: (u) => [0, -50 * (1 - Math.cos(4 * Math.PI * u))],
};
const again = (id) => ({ id, seconds: 38.5, every: 3.5 }); // 등록은 3초 세고 4초 녹화하므로 녹화마다 모션이 한 번씩 들어간다
const USUAL = [
  { seconds: 51 }, // 평소 움직임
  ...[1, 2].flatMap(() => [{ id: 'next', seconds: 4 }, { id: 'chat', seconds: 4 }, { id: 'end', seconds: 5 }]),
  { none: true, seconds: 12 }, // 손이 없음. 이것이 끝나면 등록할 수 있는 때다
  again('chat'),
  { seconds: 22.5 },
];
const FIRST = ['next', 'chat', 'end'].flatMap((id) => [{ none: true, seconds: 12 }, again(id), { seconds: 6 }]); // 처음 등록
const TALK = [{ seconds: 30 }];

// 화면마다 두 손의 자리. 없으면 null이다.
function framesOf(scenes) {
  const frames = [];
  for (const { id, none, seconds, every = Infinity } of scenes) {
    for (let i = 0; i < seconds * 30; i += 1) {
      const turn = (2 * Math.PI * frames.length) / 150; // 5초에 한 번 흔들린다
      const u = (((i / 30) % every) * 1000 - LEAD_MS) / DO_MS;
      const [x, y] = id && u > 0 && u < 1 ? PATHS[id](u) : [0, 0];
      frames.push(none ? null : [[140 + 20 * Math.sin(turn), 310 + 16 * Math.cos(turn), turn], [455 + 20 * Math.sin(turn + 2) + x, 310 + 16 * Math.cos(turn) + y, turn + 1]]);
    }
  }
  return frames;
}

// 브라우저 안에서 손 그림을 한 번 그려 두고, draw(두 손의 자리)가 JPEG 한 장을 돌려준다. 실제 사람의 영상이 아니다.
const PAINTER = `(() => {
  const fingers = [[[340,560],[250,470],[195,390],[160,325]],[[370,430],[335,290],[322,205],[315,135]],[[450,415],[445,260],[443,165],[441,85]],[[525,430],[545,285],[556,195],[563,120]],[[595,470],[640,360],[662,290],[678,230]]];
  const widths = [[110,84,68,56],[84,72,62,52],[86,74,64,54],[82,70,60,50],[74,60,52,44]];
  const hand = Object.assign(document.createElement('canvas'), { width: 900, height: 900 });
  const h = hand.getContext('2d');
  const limb = (p, w, k) => { for (let i = 0; i + 1 < p.length; i++) for (let u = 0; u <= 1; u += .02) { h.beginPath(); h.arc(p[i][0] + (p[i+1][0] - p[i][0]) * u, p[i][1] + (p[i+1][1] - p[i][1]) * u, Math.max(1, (w[i] + (w[i+1] - w[i]) * u) / 2 - k), 0, 7); h.fill(); } };
  for (let k = 0; k < 26; k += 2) {
    const q = .66 + .36 * k / 26;
    h.fillStyle = 'rgb(' + [224, 172, 142].map((c) => c * q) + ')';
    h.beginPath(); for (const p of [[330 + k, 410 + k], [620 - k, 430 + k], [610 - k, 640], [560 - k, 730], [380 + k, 730], [320 + k, 620]]) h.lineTo(...p); h.fill();
    fingers.forEach((f, i) => limb(f, widths[i], k)); limb([[470, 650], [475, 900]], [190, 180], k);
  }
  h.filter = 'blur(2px)'; h.strokeStyle = 'rgba(120,70,50,.55)'; h.lineWidth = 6;
  fingers.forEach((f, i) => f.slice(1, 3).forEach((p, j) => { const w = widths[i][j + 1] * .33; h.beginPath(); h.moveTo(p[0] - w, p[1]); h.lineTo(p[0] + w, p[1]); h.stroke(); }));
  for (const l of [[[350,470],[430,490],[590,480]],[[360,540],[470,540],[580,600]],[[420,500],[380,600],[430,720]]]) { h.beginPath(); h.moveTo(...l[0]); h.quadraticCurveTo(...l[1], ...l[2]); h.stroke(); }
  const page = Object.assign(document.createElement('canvas'), { width: 640, height: 480 });
  const g = page.getContext('2d');
  const back = g.createLinearGradient(0, 0, 640, 480); back.addColorStop(0, '#46545f'); back.addColorStop(1, '#646c74');
  window.draw = (hands) => {
    g.fillStyle = back; g.fillRect(0, 0, 640, 480); g.fillStyle = '#786e62'; g.fillRect(60, 30, 120, 90);
    hands?.forEach(([x, y, turn], i) => { g.save(); g.translate(x, y); g.scale(i ? -1 : 1, 1); g.rotate(.1 * Math.sin(turn)); g.drawImage(hand, -150, -150, 300, 300); g.restore(); });
    return page.toDataURL('image/jpeg', .9).split(',')[1];
  };
})()`;

async function makeVideo(folder, name, scenes) {
  const file = join(folder, `${name}.mjpeg`);
  const edge = await openEdge(folder);
  try {
    const frames = framesOf(scenes);
    const size = Math.ceil(frames.length / 6);
    // 탭마다 프로세스가 달라 여섯으로 나눠 그린다
    const parts = await Promise.all(Array.from({ length: 6 }, async (_, k) => {
      const tab = await edge.tab();
      await tab.run(PAINTER);
      const pictures = [];
      for (let i = k * size; i < Math.min(frames.length, (k + 1) * size); i += 50) {
        pictures.push(...await tab.run(`${JSON.stringify(frames.slice(i, Math.min(i + 50, (k + 1) * size)))}.map(draw)`));
      }
      return Buffer.concat(pictures.map((p) => Buffer.from(p, 'base64')));
    }));
    writeFileSync(file, Buffer.concat(parts));
  } finally {
    await edge.close();
  }
  return file;
}

// ---- 페이지 안에서 재는 것. 페이지의 파일은 고치지 않는다 ----

const IN_PAGE = `(() => {
  const run = window.__run = { finds: [], did: {}, skip: false, last: null, resting: false, held: null, gone: null, back: 0 };
  run.found = (from, hands) => {
    run.finds.push([run.skip || run.last === null ? null : from - run.last, hands]);
    run.last = from;
    if (!hands) run.gone ??= from;
    else { if (run.gone !== null && from - run.gone > 8000) run.back += 1; run.gone = null; }
  };
  run.ignore = (on) => { run.skip = on; run.last = null; };
  run.rest = (on) => { run.resting = on; run.last = run.gone = null; if (!on) { const go = run.held; run.held = null; go?.(); } };
  const ask = HTMLVideoElement.prototype.requestVideoFrameCallback;
  HTMLVideoElement.prototype.requestVideoFrameCallback = function (callback) {
    return ask.call(this, (...a) => { if (run.resting) run.held = () => callback(...a); else callback(...a); });
  };
  // 쉬는 동안에는 새 화면이 왔다고 알리지 않는다.
  const quality = HTMLVideoElement.prototype.getVideoPlaybackQuality;
  HTMLVideoElement.prototype.getVideoPlaybackQuality = function () { return run.resting ? { totalVideoFrames: 0 } : quality.call(this); };
  const post = Worker.prototype.postMessage;
  Worker.prototype.postMessage = function (data, ...rest) {
    return post.call(this, data.hands ? { ...data, at: performance.timeOrigin + performance.now() } : data, ...rest);
  };
  addEventListener('DOMContentLoaded', () => {
    const [did, dialog] = ['did', 'confirm'].map((id) => document.getElementById(id));
    if (!did) return;
    new MutationObserver(() => { const key = did.textContent.split(' ').slice(0, 2).join(' '); run.did[key] = (run.did[key] ?? 0) + 1; }).observe(did, { childList: true });
    let since = null;
    setInterval(() => {
      if (!dialog.open) since = null;
      else if (Date.now() - (since ??= Date.now()) > 1500) document.getElementById('endNo').click();
    }, 250);
  });
})()`;

// 그리는 Worker 안에서, 손을 찾은 때부터 그 손을 다 그린 때까지를 잰다.
const IN_WORKER = `(() => {
  const run = self.__run = { draws: [], resting: false, held: null };
  let at = null;
  let painted = false;
  run.rest = (on) => { run.resting = on; at = null; if (!on) { const go = run.held; run.held = null; go?.(); } };
  addEventListener('message', ({ data }) => { if (data.at) at ??= data.at; });
  const clear = OffscreenCanvasRenderingContext2D.prototype.clearRect;
  OffscreenCanvasRenderingContext2D.prototype.clearRect = function (...a) { painted = true; return clear.apply(this, a); };
  const ask = self.requestAnimationFrame.bind(self);
  self.requestAnimationFrame = (callback) => ask((t) => {
    if (run.resting) { run.held = () => self.requestAnimationFrame(callback); return; }
    painted = false;
    callback(t);
    if (!painted || at === null) return;
    run.draws.push(performance.timeOrigin + performance.now() - at);
    at = null;
  });
})()`;

// 진짜 모델을 그대로 부르고, 부른 때와 보인 손의 수만 적는다. same: 손 찾는 기준이 다른 옛 페이지도 지금과 같게 한다
const wrapped = (same) => `export * from './vision_bundle.mjs?real';
import { GestureRecognizer as Real } from './vision_bundle.mjs?real';
export const GestureRecognizer = { async createFromOptions(files, options) {
  const model = await Real.createFromOptions(files, { ...options${same ? ', minHandDetectionConfidence: 0.3, minHandPresenceConfidence: 0.3, minTrackingConfidence: 0.3' : ''} });
  const find = model.recognizeForVideo.bind(model);
  model.recognizeForVideo = (...a) => { const from = performance.now(); const out = find(...a); __run.found(from, out.landmarks.length); return out; };
  return model;
} };`;

// ---- Edge ----

async function connect(url) {
  const ws = new WebSocket(url);
  await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = () => reject(new Error('Edge에 이어지지 않는다')); });
  const waiting = new Map();
  const on = {};
  let id = 0;
  ws.onclose = () => { for (const { reject } of waiting.values()) reject(new Error('Edge가 꺼졌다')); };
  ws.onmessage = ({ data }) => {
    const m = JSON.parse(data);
    if (!m.id) return void on[m.method]?.(m.params, m.sessionId);
    const { resolve, reject } = waiting.get(m.id);
    waiting.delete(m.id);
    if (m.error) reject(new Error(m.error.message));
    else resolve(m.result);
  };
  const send = (method, params = {}, sessionId = undefined) => new Promise((resolve, reject) => {
    waiting.set(++id, { resolve, reject });
    ws.send(JSON.stringify({ id, method, params, sessionId }));
  });
  const run = async (expression, sessionId) => {
    const { result, exceptionDetails: e } = await send('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true }, sessionId);
    if (e) throw new Error(e.exception?.description ?? e.text);
    return result.value;
  };
  return { on, send, run };
}

// 따로 만든 임시 프로필로 켠다. video: 가짜 카메라가 되풀이할 영상
async function openEdge(folder, video = null) {
  const profile = mkdtempSync(join(folder, 'edge-'));
  const child = spawn(EDGE, ['--headless=new', '--remote-debugging-port=0', `--user-data-dir=${profile}`, '--no-first-run', '--window-size=1600,1000',
    '--use-fake-ui-for-media-stream', '--use-fake-device-for-media-stream', ...(video ? [`--use-file-for-fake-video-capture=${video}`] : []), 'about:blank'], { stdio: 'ignore' });
  const ready = join(profile, 'DevToolsActivePort');
  for (let i = 0; !existsSync(ready); i += 1) {
    if (i > 300) { child.kill(); throw new Error('Edge가 켜지지 않는다'); }
    await sleep(100);
  }
  await sleep(300);
  const [port, path] = readFileSync(ready, 'utf8').split('\n');
  const browser = await connect(`ws://127.0.0.1:${port}${path.trim()}`);
  return {
    browser,
    async tab() {
      const { webSocketDebuggerUrl } = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, { method: 'PUT' })).json();
      return connect(webSocketDebuggerUrl);
    },
    async close() {
      const gone = new Promise((resolve) => { child.once('exit', resolve); });
      browser.send('Browser.close').catch(() => {});
      await Promise.race([gone, sleep(5000)]);
      child.kill();
    },
  };
}

// 페이지를 열고 카메라를 켠다. saved: 등록해 둔 모션(저장된 글 그대로), same: wrapped를 본다
async function openPage(folder, video, url, { saved = null, same = false } = {}) {
  const edge = await openEdge(folder, video);
  const tab = await edge.tab();
  const problems = [];
  const asked = new Map(); // 보낸 요청. 보안 정책이 막은 것은 나가지 않았으므로 뺀다
  const workers = [];
  const watch = (session) => Promise.all(['Network', 'Runtime'].map((name) => tab.send(`${name}.enable`, {}, session)));
  tab.on['Network.requestWillBeSent'] = ({ requestId, request }) => { if (/^(http|ws)/.test(request.url) && !request.url.startsWith(new URL(url).origin)) asked.set(requestId, request.url); };
  tab.on['Network.loadingFailed'] = ({ requestId, blockedReason }) => { if (blockedReason === 'csp') asked.delete(requestId); };
  tab.on['Runtime.exceptionThrown'] = ({ exceptionDetails: e }) => problems.push(e.exception?.description ?? e.text);
  tab.on['Inspector.targetCrashed'] = () => problems.push('페이지가 죽었다');
  tab.on['Fetch.requestPaused'] = ({ requestId }) => tab.send('Fetch.fulfillRequest', { requestId, responseCode: 200, responseHeaders: [{ name: 'Content-Type', value: 'text/javascript' }], body: Buffer.from(wrapped(same)).toString('base64') });
  tab.on['Target.attachedToTarget'] = async ({ sessionId, targetInfo }) => {
    if (targetInfo.type === 'worker') {
      workers.push(sessionId);
      await watch(sessionId);
      await tab.run(IN_WORKER, sessionId);
    }
    await tab.send('Runtime.runIfWaitingForDebugger', {}, sessionId);
  };
  await watch();
  await tab.send('Page.enable');
  await tab.send('Fetch.enable', { patterns: [{ urlPattern: '*vision_bundle.mjs' }] });
  await tab.send('Target.setAutoAttach', { autoAttach: true, waitForDebuggerOnStart: true, flatten: true });
  await tab.send('Page.addScriptToEvaluateOnNewDocument', { source: `${IN_PAGE};${saved ? `localStorage.setItem('gesture-motions', ${JSON.stringify(saved)})` : ''}` });
  const until = async (expression, ms, what) => {
    for (const end = Date.now() + ms; !(await tab.run(expression));) {
      if (Date.now() > end) throw new Error(`${what}을 기다리다 그만둔다: ${await tab.run("guideBig.textContent + ' ' + guideSmall.textContent + ' ' + error.textContent")}`);
      await sleep(100);
    }
  };
  await tab.send('Page.navigate', { url });
  await until("document.readyState === 'complete' && Boolean(document.getElementById('camera')?.onclick)", 20000, '페이지');
  await tab.run('camera.click()');
  await until('__run.finds.length > 0', 60000, '첫 손 찾기');

  const click = (label) => tab.run(`document.querySelector('[aria-label="${label}"]').click()`);
  const both = (expression) => Promise.all([tab.run(expression), ...workers.map((w) => tab.run(expression, w))]);
  return {
    ...tab, edge, problems, workers, until, click,
    outside: () => [...asked.values()],
    rest: (on) => both(`__run.rest(${on})`),
    take: async () => {
      const [finds, ...draws] = await Promise.all([tab.run('__run.finds.splice(0)'), ...workers.map((w) => tab.run('__run.draws.splice(0)', w))]);
      return { finds, draws: draws.flat() };
    },
    // 페이지와 Worker의 JS 메모리(MB). 다룬 배열과 wasm도 넣는다. clean이면 쓰지 않는 것을 먼저 정리한다.
    async memory(clean) {
      const sessions = [undefined, ...workers];
      if (clean) {
        await tab.run('__run.ignore(true)');
        for (const s of sessions) await tab.send('HeapProfiler.collectGarbage', {}, s);
        await tab.run('__run.ignore(false)');
      }
      const all = await Promise.all(sessions.map((s) => tab.send('Runtime.getHeapUsage', {}, s)));
      return all.map((m) => (m.usedSize + (m.embedderHeapUsedSize ?? 0) + (m.backingStorageSize ?? 0)) / 2 ** 20);
    },
    // 등록 화면을 사용자처럼 끝까지 누른다. 손이 없다가 나타나는 때에 시작한다.
    async register(id) {
      const { back, was } = await tab.run("({ back: __run.back, was: localStorage.getItem('gesture-motions') })");
      await until(`__run.back > ${back}`, 400000, '등록할 때');
      await tab.run(`document.querySelector('[aria-label^="${labelOf(id)}"][aria-label$="등록"]').click()`);
      for (const end = Date.now() + 400000; ;) {
        const step = await tab.run("save.hidden ? proceed.hidden ? '' : (proceed.click(), proceed.textContent) : (save.click(), 'saved')");
        if (step === 'saved') break;
        if (Date.now() > end) throw new Error(`등록이 끝나지 않는다: ${await tab.run('guideSmall.textContent')}`);
        await sleep(300);
      }
      const saved = await tab.run("localStorage.getItem('gesture-motions')");
      if (saved === was) throw new Error('등록했는데 저장된 모션이 그대로다');
      return saved;
    },
  };
}

// ---- 재기 ----

const run = promisify(execFile);
const privateMb = async (pids) => (await run('powershell', ['-NoProfile', '-Command', pids.map((pid) => `(Get-Process -Id ${pid}).PrivateMemorySize64`).join(';')])).stdout.trim().split(/\s+/).map((b) => Number(b) / 2 ** 20);

// 그 탭의 프로세스: 손 찾기를 도는 렌더러가 CPU를 가장 많이 쓴다
async function processesOf({ browser }) {
  const { processInfo } = await browser.send('SystemInfo.getProcessInfo');
  const top = (type) => processInfo.filter((p) => p.type === type).sort((a, b) => b.cpuTime - a.cpuTime)[0].id;
  return [top('renderer'), top('GPU')];
}

// PC 전체가 바쁜 정도(%). 앞에서 부른 뒤로 잰다.
function createBusy() {
  const read = () => cpus().reduce(([idle, all], { times }) => [idle + times.idle, all + Object.values(times).reduce((a, b) => a + b, 0)], [0, 0]);
  let last = read();
  return () => {
    const now = read();
    const busy = 100 * (1 - (now[0] - last[0]) / (now[1] - last[1]));
    last = now;
    return busy;
  };
}

// 두 페이지를 짧게 번갈아 깨워 1초당 손 찾는 횟수를 잰다. 짝의 수는 미리 정한다. 손이 거의 없던 짝은 버리고 다시 잰다.
async function alternate([a, b], count, save, during = () => () => {}) {
  const measure = async (page) => {
    await sleep(PAIR.calmMs);
    await page.rest(false);
    const stop = during(page);
    await sleep(PAIR.settleMs);
    await page.take();
    await sleep(PAIR.measureMs);
    const { finds } = await page.take();
    await page.rest(true);
    await stop();
    return rateOf(finds);
  };
  await Promise.all([a.rest(true), b.rest(true)]);
  const busy = createBusy();
  const ratios = [];
  for (let i = 0; ratios.length < count; i += 1) {
    if (i >= 2 * count) throw new Error('손이 보인 짝이 너무 적다');
    const started = Date.now();
    const rates = [];
    for (const k of i % 2 ? [1, 0] : [0, 1]) rates[k] = await measure([a, b][k]);
    if (Date.now() - started > 60000) throw new Error('도중에 PC가 멈추거나 잠들었다. 이 측정은 버린다');
    const ok = rates.every((r) => r !== null);
    save({ pair: i + 1, at: new Date().toISOString(), rates, busy: busy(), ok });
    if (ok) ratios.push((100 * rates[0]) / rates[1]);
  }
  return spread(ratios);
}

const table = (head, rows) => console.log(['', head, head.map(() => '---'), ...rows].map((r) => (r ? `| ${r.join(' | ')} |` : '')).join('\n'));
const showPairs = (title, s) => table(['번갈아 잰 것', '짝', '평균', '95% 오차 범위', '가운데 값'], [[title, s.n, ...[s.mean, `${s.low.toFixed(1)}~${s.high.toFixed(1)}`, s.median].map((v) => (typeof v === 'number' ? `${v.toFixed(1)}%` : v))]]);

async function long(folder, save, url, minutes, pairs) {
  const spans = spansOf(minutes);
  console.log('지어낸 손 영상을 만들고 모션 셋을 등록한다(약 6분).');
  const first = await openPage(folder, await makeVideo(folder, 'first', FIRST), url);
  let saved;
  try {
    for (const id of ['next', 'chat', 'end']) saved = await first.register(id);
  } finally {
    await first.edge.close();
  }

  const video = await makeVideo(folder, 'usual', USUAL);
  const page = await openPage(folder, video, url, { saved });
  let fresh;
  try {
    const pids = await processesOf(page.edge);
    const busy = createBusy();
    const rows = [];
    const registering = [];
    await page.take();
    console.log(`${new Date().toLocaleTimeString()}부터 ${minutes}분 동안 잰다.`);
    for (let minute = 1, from = Date.now(), last = from; minute <= minutes; minute += 1) {
      await sleep(from + minute * 60000 - Date.now());
      if (Date.now() - last > 90000) throw new Error('도중에 PC가 멈추거나 잠들었다. 이 측정은 버린다');
      last = Date.now();
      const { finds, draws } = await page.take();
      const gaps = finds.map(([gap]) => gap).filter((gap) => gap !== null);
      // 도중에 늘 정리하면 평소보다 메모리가 적게 들므로, 견주는 때에만 정리한다.
      const clean = spans.early.includes(minute) || spans.late.includes(minute);
      const [js, worker = 0] = await page.memory(clean);
      const [tab, gpu] = await privateMb(pids);
      const row = { minute, at: new Date().toISOString(), perSecond: 1000 / mean(gaps), slow: gaps.filter((g) => g > SLOW_MS).length, longest: Math.max(...gaps), draw: median(draws), clean, js, worker, tab, gpu, busy: busy(), did: await page.run('((did) => { __run.did = {}; return did; })(__run.did)') };
      save(row);
      rows.push({ ...row, draws });
      if (minute % REGISTER_EVERY === 0 && minute < minutes) registering.push(page.register('chat').then(() => null, (e) => e));
      if (page.problems.length) throw new Error(page.problems.join('\n'));
    }
    const failed = (await Promise.all(registering)).filter(Boolean);

    const pick = (list) => rows.filter((r) => list.includes(r.minute));
    const [a, b] = [spans.early, spans.late].map(pick);
    const line = (name, of, digits = 1) => { const [x, y] = [of(a), of(b)]; return [name, x.toFixed(digits), y.toFixed(digits), (y - x).toFixed(digits)]; };
    const average = (key) => (list) => mean(list.map((r) => r[key]));
    table(['잰 것', `처음(${spans.early[0] - 1}~${spans.early.at(-1)}분)`, `끝(${spans.late[0] - 1}~${spans.late.at(-1)}분)`, '차이'], [
      line('1초당 손 찾는 횟수', average('perSecond')),
      line('JS 메모리: 페이지와 Worker(정리한 뒤, MB)', (list) => mean(list.map((r) => r.js + r.worker))),
      line('탭 프로세스 전체(MB)', average('tab')),
      line('그래픽 프로세스(MB, 참고)', average('gpu')),
      line('0.2초 넘게 벌어진 수', (list) => list.reduce((sum, r) => sum + r.slow, 0), 0),
      line('손을 찾은 뒤 다 그릴 때까지의 가운데 값(ms)', (list) => median(list.flatMap((r) => r.draws))),
      line('PC 전체가 바쁜 정도(%)', average('busy')),
    ]);

    await page.rest(true);
    fresh = await openPage(folder, video, url, { saved });
    await sleep(60000);
    showPairs(`오래 켠 페이지 ÷ 새로 연 페이지(1초당 손 찾는 횟수)`, await alternate([page, fresh], pairs, save));
    await fresh.edge.close();
    fresh = null;

    // 오래 켠 뒤에도 기능이 되는가
    await page.rest(false);
    const checks = [];
    for (const [id, text] of [['next', '다음'], ['chat', '채팅을'], ['end', '방송을']]) {
      await page.click(`${labelOf(id)} 실행`);
      checks.push([`버튼: ${labelOf(id)}`, (await page.run('did.textContent')).startsWith(`버튼: ${text}`)]);
      if (id === 'end') checks.push(['확인 창이 열림', await page.run('document.getElementById("confirm").open')]);
      await sleep(2500);
    }
    checks.push(['확인 창이 닫힘', !(await page.run('document.getElementById("confirm").open'))]);
    await page.run('__run.did = {}');
    checks.push(['다시 등록', await page.register('chat').then(() => true, () => false)]);
    // 영상이 한 바퀴 도는 동안 세 모션을 모두 알아보는가
    for (const [id, text] of [['next', '다음'], ['chat', '채팅을'], ['end', '방송을']]) {
      checks.push([`모션: ${labelOf(id)}`, await page.until(`Object.keys(__run.did).some((key) => key.startsWith('모션: ${text}'))`, 155000, id).then(() => true, () => false)]);
    }
    checks.push([`도중의 등록 ${registering.length}번`, !failed.length], ['오류 없음', !page.problems.length && (await page.run('error.hidden'))], ['바깥 요청 없음', !page.outside().length]);
    save({ checks, failed: failed.map(String), problems: page.problems, outside: page.outside() });
    table([`${minutes}분 뒤의 기능`, '결과'], checks.map(([name, ok]) => [name, ok ? '됨' : '안 됨']));
  } finally {
    await Promise.all([page.edge.close(), fresh?.edge.close()]);
  }
}

async function effects(folder, save, url, oldUrl, pairs) {
  const video = await makeVideo(folder, 'talk', TALK);
  const pages = [];
  try {
    for (const address of [url, oldUrl]) pages.push(await openPage(folder, video, address, { same: true }));
    await sleep(60000);
    const during = (page) => {
      let n = 0;
      const press = () => page.click(`${labelOf(['next', 'chat'][n++ % 2])} 실행`);
      let last = press();
      const timer = setInterval(() => { last = press(); }, EFFECT_EVERY);
      return () => { clearInterval(timer); return last; };
    };
    showPairs('효과가 이어질 때: 지금 ÷ 꾸미기 전(1초당 손 찾는 횟수)', await alternate(pages, pairs, save, during));
    const problems = pages.flatMap((p) => p.problems);
    console.log(problems.length ? problems.join('\n') : '오류 없음');
  } finally {
    await Promise.all(pages.map((p) => p.edge.close()));
  }
}

const listen = async (server) => {
  await new Promise((resolve) => { server.listen(0, '127.0.0.1', resolve); }); // 비어 있는 포트를 받는다
  return `http://127.0.0.1:${server.address().port}/gesture/`;
};

if (import.meta.main) {
  const [mode, ...rest] = process.argv.slice(2);
  if (!['long', 'effects'].includes(mode) || (mode === 'effects' && !rest[0])) throw new Error('파일 맨 위의 켜는 법을 본다');
  mkdirSync(OUT, { recursive: true });
  const file = join(OUT, `${mode}-${new Date().toISOString().replace(/\D/g, '')}.jsonl`); // 시각은 UTC
  const save = (row) => appendFileSync(file, `${JSON.stringify(row)}\n`);
  const folder = mkdtempSync(join(tmpdir(), 'gesture-longrun-'));
  const servers = [createPage()];
  try {
    const url = await listen(servers[0]);
    if (mode === 'long') await long(folder, save, url, Number(rest[0] ?? 120), Number(rest[1] ?? 40));
    else {
      servers.push((await import(pathToFileURL(join(rest[0], 'gesture', 'serve.mjs')))).createPage());
      await effects(folder, save, url, await listen(servers[1]), Number(rest[1] ?? 200));
    }
    console.log(`\n남긴 것: ${file}`);
  } finally {
    for (const server of servers) { server.close(); server.closeAllConnections(); }
    try { rmSync(folder, { recursive: true, force: true, maxRetries: 10, retryDelay: 500 }); } catch (e) { console.error(`임시 폴더가 남았다: ${folder} (${e.code})`); }
  }
}
