// 카메라, 모델, 화면을 잇는다. 언제 실행할지는 rules.mjs, 시험을 세는 법은 exam.mjs가 정한다.
import { CONFIG, createHold } from './rules.mjs';
import { COMMANDS, SHAPES, createExam, reportTables, reportText } from './exam.mjs';

const $ = (id) => document.getElementById(id);
const MODELS = new URL('../models/gesture/', import.meta.url).href;
const FILES = {
  library: `${MODELS}tasks-vision/vision_bundle.mjs`,
  loader: `${MODELS}tasks-vision/wasm/vision_wasm_internal.js`,
  wasm: `${MODELS}tasks-vision/wasm/vision_wasm_internal.wasm`,
  model: `${MODELS}gesture_recognizer.task`,
};

// ---- 가짜 상품과 채팅 ----

const PRODUCTS = [
  ['가짜 상품 1: 구름 머그컵', '12,000원 · 350ml'],
  ['가짜 상품 2: 달빛 담요', '29,000원 · 100×150cm'],
  ['가짜 상품 3: 바람 손선풍기', '18,000원 · 3단 바람'],
];
let product = 0;

function move(by) {
  product = (product + by + PRODUCTS.length) % PRODUCTS.length;
  [$('product').textContent, $('detail').textContent] = PRODUCTS[product];
}

function fold() {
  const open = $('chat').hidden;
  $('chat').hidden = !open;
  $('fold').textContent = open ? '채팅 접기' : '채팅 펴기';
  $('fold').setAttribute('aria-expanded', String(open));
}

function execute(command) {
  if (command === 'Victory') {
    move(1);
    $('did').textContent = `브이: 다음 상품으로 넘겼습니다 → ${PRODUCTS[product][0]}`;
  } else {
    fold();
    $('did').textContent = `주먹: 채팅을 ${$('chat').hidden ? '접었습니다' : '폈습니다'}`;
  }
}

// ---- 모델과 카메라 ----

class Problem extends Error {}

const CAMERA_PROBLEMS = {
  NotFoundError: '카메라를 찾지 못했습니다.\n할 일: 카메라를 연결한 뒤 "카메라 켜기"를 다시 누르세요.',
  NotAllowedError: '카메라 사용이 거부되었습니다.\n할 일: 주소창 왼쪽의 사이트 설정에서 카메라를 허용하고 "카메라 켜기"를 다시 누르세요. 그래도 안 되면 Windows 설정의 개인 정보 > 카메라를 확인하세요.',
  NotReadableError: '카메라를 열지 못했습니다. 다른 프로그램이 쓰고 있을 수 있습니다.\n할 일: 카메라를 쓰는 프로그램을 닫고 "카메라 켜기"를 다시 누르세요.',
};

let recognizer = null;

async function loadRecognizer() {
  const missing = [];
  for (const url of Object.values(FILES)) {
    const { ok } = await fetch(url, { method: 'HEAD' });
    if (!ok) missing.push(new URL(url).pathname.slice(1));
  }
  if (missing.length) {
    throw new Problem(`손동작 모델 파일이 없습니다: ${missing.join(', ')}\n할 일: gesture/README.md의 "내려받기"를 한 뒤 이 페이지를 새로 고침하세요.`);
  }
  const { FilesetResolver, GestureRecognizer } = await import(FILES.library);
  const fileset = await FilesetResolver.forVisionTasks(`${MODELS}tasks-vision/wasm`);
  return GestureRecognizer.createFromOptions(fileset, {
    baseOptions: { modelAssetPath: FILES.model, delegate: 'CPU' },
    runningMode: 'VIDEO',
    numHands: 2,
  });
}

async function openCamera() {
  if (!navigator.mediaDevices) throw new Problem('이 주소에서는 카메라를 쓸 수 없습니다.\n할 일: http://127.0.0.1 주소로 여세요.');
  try {
    return await navigator.mediaDevices.getUserMedia({ video: { width: 640, height: 480 }, audio: false });
  } catch (e) {
    throw new Problem(CAMERA_PROBLEMS[e.name] ?? `카메라를 열지 못했습니다(${e.name}).\n할 일: 카메라 연결을 확인하고 "카메라 켜기"를 다시 누르세요.`);
  }
}

function showError(e) {
  const text = e instanceof Problem ? e.message : `손동작 알아보기를 켜지 못했습니다(${e.message ?? e}).\n할 일: 이 페이지를 새로 고침하고, 그래도 안 되면 README의 명령으로 페이지를 다시 켜세요.`;
  $('error').textContent = `${text}\n버튼은 계속 쓸 수 있습니다.`;
  $('error').hidden = false;
}

let stream = null;
let hold = null;
let frame = 0;

async function startCamera() {
  $('error').hidden = true;
  $('camera').disabled = true;
  $('seen').textContent = '손동작 모델을 여는 중입니다…';
  try {
    recognizer ??= await loadRecognizer();
    $('seen').textContent = '카메라를 여는 중입니다…';
    stream = await openCamera();
    stream.getVideoTracks()[0].addEventListener('ended', () => {
      stopCamera();
      showError(new Problem('카메라가 끊겼습니다.\n할 일: 카메라 연결을 확인하고 "카메라 켜기"를 다시 누르세요.'));
    });
    $('video').srcObject = stream;
    await $('video').play();
    hold = createHold(Object.keys(COMMANDS));
    $('camera').textContent = '카메라 끄기';
    $('exam').disabled = false;
    frame = $('video').requestVideoFrameCallback(look);
  } catch (e) {
    stopCamera();
    showError(e);
  } finally {
    $('camera').disabled = false;
  }
}

function stopCamera() {
  $('video').cancelVideoFrameCallback(frame);
  stream?.getTracks().forEach((track) => track.stop());
  stream = null;
  $('video').srcObject = null;
  if (exam) finishExam();
  $('camera').textContent = '카메라 켜기';
  $('exam').disabled = true;
  $('hold').value = 0;
  $('seen').textContent = '카메라가 꺼져 있습니다.';
}

// 카메라의 새 화면이 올 때마다 한 번 돈다.
function look() {
  const video = $('video');
  frame = video.requestVideoFrameCallback(look);
  let hands;
  try {
    hands = recognizer.recognizeForVideo(video, performance.now()).gestures
      .filter((g) => g.length)
      .map(([g]) => ({ name: g.categoryName, score: g.score }));
  } catch (e) {
    stopCamera();
    showError(e);
    return;
  }
  const now = performance.now();
  const result = hold(now, hands);
  $('hold').value = result.progress;
  $('seen').textContent = result.latched
    ? '실행했습니다. 손을 풀었다가 다시 하세요.'
    : `보이는 손: ${hands.map((h) => `${SHAPES[h.name] ?? '모르는 모양'} ${h.score.toFixed(2)}`).join(', ') || '없음'}`;
  if (result.fired) execute(result.fired);
  if (exam) {
    exam.step(now, hands, result);
    showGuide();
  }
}

// ---- 시험 ----

let exam = null;
let wakeLock = null;

function setText(el, text) {
  if (el.textContent !== text) el.textContent = text; // 같은 글을 다시 쓰면 화면 읽기 프로그램이 되풀이해 읽는다
}

function showGuide() {
  const v = exam.view();
  if (v.phase === 'done') return finishExam();
  const isTalk = v.total === 0;
  $('ready').hidden = v.phase !== 'ready';
  const count = isTalk ? '' : `${v.section} ${v.index + 1}/${v.total}`;
  const [big, small] = {
    ready: isTalk
      ? ['상품을 들고 평소처럼 설명할 준비를 하세요', '손짓 명령은 하지 않습니다. 준비되면 "준비됐어요"를 누르세요.']
      : [`${v.section}으로 할 준비를 하세요`, '안내가 나오면 그 손 모양을 하고, 실행되면 손을 푸세요. 준비되면 "준비됐어요"를 누르세요.'],
    rest: ['손을 푸세요', count],
    go: [`${COMMANDS[v.target]}!`, count],
    talk: ['상품을 들고 평소처럼 설명하세요', `남은 시간 ${Math.floor(Math.ceil(v.leftMs / 1000) / 60)}분 ${Math.ceil(v.leftMs / 1000) % 60}초`],
  }[v.phase];
  setText($('guideBig'), big);
  setText($('guideSmall'), small);
}

async function startExam() {
  exam = createExam();
  hold = createHold(Object.keys(COMMANDS));
  $('exam').textContent = '시험 그만두기';
  $('camera').disabled = true;
  $('guide').hidden = false;
  $('result').hidden = true;
  showGuide();
  // 5분 동안 마우스를 만지지 않으므로 화면이 꺼지지 않게 한다. 안 되는 브라우저면 그냥 진행한다.
  wakeLock = await navigator.wakeLock?.request('screen').catch(() => null);
}

function finishExam() {
  const report = exam.report();
  exam = null;
  wakeLock?.release();
  $('exam').textContent = '시험 시작';
  $('camera').disabled = false;
  $('guide').hidden = true;
  $('ready').hidden = true;

  $('tables').replaceChildren(...reportTables(report).flatMap(({ title, head, rows }) => {
    const h = document.createElement('h3');
    h.textContent = title;
    const table = document.createElement('table');
    const fill = (tr, tag, cells) => cells.forEach((c) => { tr.appendChild(document.createElement(tag)).textContent = c; });
    fill(table.createTHead().insertRow(), 'th', head);
    const body = table.createTBody();
    rows.forEach((cells) => fill(body.insertRow(), 'td', cells));
    return [h, table];
  }));
  $('copied').textContent = '';
  $('copy').onclick = async () => {
    try {
      await navigator.clipboard.writeText(reportText(report));
      $('copied').textContent = '복사했습니다.';
    } catch {
      $('copied').textContent = '복사하지 못했습니다. 위의 표를 마우스로 선택해 복사하세요.';
    }
  };
  $('result').hidden = false;
}

// ---- 시작 ----

$('config').textContent = `손 모양을 ${CONFIG.holdMs / 1000}초 유지하면 실행합니다(점수 기준 ${CONFIG.minScore}, 다시 하려면 손을 ${CONFIG.releaseMs / 1000}초 풀기).`;
move(0);
$('prev').onclick = () => move(-1);
$('next').onclick = () => move(1);
$('fold').onclick = fold;
$('camera').onclick = () => (stream ? stopCamera() : startCamera());
$('exam').onclick = () => (exam ? finishExam() : startExam());
$('ready').onclick = () => exam.ready();
