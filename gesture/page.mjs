// 카메라, 모델, 화면을 잇는다. 모션을 알아보는 규칙은 motion.mjs, 등록 순서는 register.mjs, 시험을 세는 법은 exam.mjs, 손 기록은 record.mjs, 손 표시와 실행 효과는 hologram.mjs가 정한다.
import { ACTIONS, CONFIG, TAKES, createRecognizer, createTracker, labelOf, pack, unpack } from './motion.mjs';
import { createRegistration } from './register.mjs';
import { createExam, reportTables, reportText } from './exam.mjs';
import { CANDIDATE_PLAN, RECORD_PLAN, createRecording } from './record.mjs';
import { createHologram, whoMoved } from './hologram.mjs';

const $ = (id) => document.getElementById(id);
const MODELS = new URL('../models/gesture/', import.meta.url).href;
const FILES = {
  library: `${MODELS}tasks-vision/vision_bundle.mjs`,
  loader: `${MODELS}tasks-vision/wasm/vision_wasm_internal.js`,
  wasm: `${MODELS}tasks-vision/wasm/vision_wasm_internal.wasm`,
  model: `${MODELS}gesture_recognizer.task`,
};

// ---- 가짜 상품, 채팅, 방송 ----

const PRODUCTS = [
  ['가짜 상품 1: 구름 머그컵', '12,000원 · 350ml'],
  ['가짜 상품 2: 달빛 담요', '29,000원 · 100×150cm'],
  ['가짜 상품 3: 바람 손선풍기', '18,000원 · 3단 바람'],
];
let product = 0;
let live = true;

function showProduct() {
  [$('product').textContent, $('detail').textContent] = PRODUCTS[product];
}

// 기능마다 할 일. 무엇을 했는지를 글로 돌려준다. 기능을 더할 때는 motion.mjs의 ACTIONS, 여기, hologram.mjs의 EFFECTS에 더한다.
const RUN = {
  next() {
    product = (product + 1) % PRODUCTS.length;
    showProduct();
    return `다음 상품으로 넘겼습니다(${PRODUCTS[product][0]}).`;
  },
  chat() {
    $('chat').hidden = !$('chat').hidden;
    return $('chat').hidden ? '채팅을 숨겼습니다.' : '채팅을 다시 보입니다.';
  },
  end() {
    if (!live) return '이미 끝난 방송입니다.';
    if (!$('confirm').open) $('confirm').showModal();
    return '방송을 끝낼지 묻는 창을 열었습니다.';
  },
};

const hologram = createHologram({
  stage: $('stage'), canvas: $('hologram'), view: $('view'), title: $('effect'), product: $('productPanel'), chat: $('chat'), dialog: $('confirm'), marks: $('marks'),
});
// 효과가 크게 보여 줄 이름. 실행한 뒤에 부른다.
const nameOf = (id) => (id === 'chat' ? `채팅 ${$('chat').hidden ? '숨김' : '보임'}` : labelOf(id));

// hand: 모션을 한 손. 버튼으로 실행하면 없다
function run(id, how, hand = null) {
  const change = () => { $('did').textContent = `${how}: ${RUN[id]()}`; };
  // 등록, 검사, 시험, 손 기록 중이거나 끝난 방송을 또 끝내려 할 때는 효과를 보여 주지 않는다.
  if (registration || exam || recording || (id === 'end' && !live)) change();
  else hologram.play(id, change, () => nameOf(id), hand, $('video').videoWidth / $('video').videoHeight);
}

function endBroadcast() {
  live = false;
  $('confirm').close();
  $('live').textContent = '방송이 끝났습니다. 다시 해 보려면 이 페이지를 새로 고침하세요.';
  $('did').textContent = '버튼: 방송을 끝냈습니다.';
}

// ---- 손 효과 켜고 끄기 ----

const EFFECTS_KEY = 'gesture-effects'; // 껐을 때만 'off'가 있다

function showEffects() {
  try {
    $('effectsOn').checked = localStorage.getItem(EFFECTS_KEY) !== 'off';
  } catch { /* 저장소를 못 읽는 브라우저에서는 켜진 채로 시작한다 */ }
  hologram.effects($('effectsOn').checked);
}

function setEffects() {
  const on = $('effectsOn').checked;
  hologram.effects(on);
  try {
    if (on) localStorage.removeItem(EFFECTS_KEY);
    else localStorage.setItem(EFFECTS_KEY, 'off');
  } catch { /* 저장하지 못해도 지금은 고른 대로 보인다 */ }
}

// ---- 등록한 모션 ----

const KEY = 'gesture-motions';
let motions = {}; // { 기능 id: 등록한 모션 세 번 }
const rows = {}; // 기능마다의 화면 줄

function notice(text) {
  $('notice').textContent = text;
  $('notice').hidden = !text;
}

function loadMotions() {
  try {
    motions = unpack(localStorage.getItem(KEY));
  } catch {
    notice('저장된 모션을 읽을 수 없어 등록하지 않은 상태로 시작합니다.\n할 일: 쓸 모션을 다시 등록하세요.');
  }
}

function setMotions(next) {
  motions = next;
  recognize = null;
  try {
    localStorage.setItem(KEY, pack(motions));
    notice('');
  } catch {
    notice('바뀐 모션을 이 브라우저에 저장하지 못했습니다. 지금은 쓸 수 있지만 페이지를 다시 열면 바뀌기 전으로 돌아갑니다.\n할 일: 브라우저가 이 사이트의 데이터 저장을 막고 있는지 확인하세요.');
  }
  refresh();
}

function addButton(parent, text, onclick, label) {
  const button = parent.appendChild(document.createElement('button'));
  button.textContent = text;
  button.onclick = onclick;
  if (label) button.setAttribute('aria-label', label);
  return button;
}

function buildRows() {
  for (const { id, label } of ACTIONS) {
    const tr = $('actions').insertRow();
    tr.insertCell().textContent = label;
    const status = tr.insertCell();
    const buttons = tr.insertCell();
    const execute = addButton(buttons, '실행', () => run(id, '버튼'), `${label} 실행`);
    const record = addButton(buttons, '', () => startRegistration(id));
    const remove = addButton(buttons, '지우기', () => {
      const { [id]: _, ...rest } = motions;
      setMotions(rest);
      $('did').textContent = `"${label}"에 등록한 모션을 지웠습니다.`;
    }, `${label} 모션 지우기`);
    rows[id] = { label, status, execute, record, remove };
  }
}

// 카메라, 등록, 시험, 손 기록의 상태에 맞춰 버튼을 켜고 끈다.
function refresh() {
  const busy = Boolean(registration || exam || recording);
  for (const [id, { label, status, execute, record, remove }] of Object.entries(rows)) {
    status.textContent = motions[id] ? '등록됨' : '등록 안 함';
    record.textContent = motions[id] ? '다시 등록' : '모션 등록';
    record.setAttribute('aria-label', `${label} ${record.textContent}`);
    execute.disabled = Boolean(exam || recording); // 시험과 손 기록 중에는 상품, 채팅, 확인 창을 바꾸지 않는다
    record.disabled = !stream || busy;
    remove.disabled = !motions[id] || busy;
  }
  $('camera').textContent = stream ? '카메라 끄기' : '카메라 켜기';
  $('camera').disabled = busy;
  $('record').textContent = recording ? '기록 그만두기' : '손 기록';
  $('record').disabled = closing || (!recording && (!stream || busy));
  $('candidates').disabled = !stream || busy || closing;
  $('exam').textContent = exam ? '시험 그만두기' : '시험 시작';
  $('exam').disabled = !exam && (!stream || busy || ACTIONS.some(({ id }) => !motions[id]));
}

// ---- 모델과 카메라 ----

class Problem extends Error {}

const CAMERA_PROBLEMS = {
  NotFoundError: '카메라를 찾지 못했습니다.\n할 일: 카메라를 연결한 뒤 "카메라 켜기"를 다시 누르세요.',
  NotAllowedError: '카메라 사용이 거부되었습니다.\n할 일: 주소창 왼쪽의 사이트 설정에서 카메라를 허용하고 "카메라 켜기"를 다시 누르세요. 그래도 안 되면 Windows 설정의 개인 정보 > 카메라를 확인하세요.',
  NotReadableError: '카메라를 열지 못했습니다. 다른 프로그램이 쓰고 있을 수 있습니다.\n할 일: 카메라를 쓰는 프로그램을 닫고 "카메라 켜기"를 다시 누르세요.',
};

// 손이 맞다고 보는 기준(0~1). 기본값은 모두 0.5다. 빠르게 움직여 번진 손과 화면 가장자리의 손은 점수가 낮아 0.5에서는 자주 놓친다.
// 더 낮추면 덜 놓치지만 손이 아닌 것을 손으로 보는 일이 크게 는다. 견준 값은 README의 "손을 찾는 기준"에 있다.
const HAND_SCORES = { minHandDetectionConfidence: 0.3, minHandPresenceConfidence: 0.3, minTrackingConfidence: 0.3 };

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
    ...HAND_SCORES,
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
let recognize = null; // 등록한 모션을 알아보는 규칙. null이면 다음 화면에서 새로 만든다
const track = createTracker(); // 효과를 시작할 손을 찾는 데만 쓴다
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
    recognize = null;
    hologram.camera(true);
    frame = $('video').requestVideoFrameCallback(look);
  } catch (e) {
    stopCamera();
    showError(e);
  }
  refresh();
}

function stopCamera() {
  $('video').cancelVideoFrameCallback(frame);
  stream?.getTracks().forEach((track) => track.stop());
  stream = null;
  $('video').srcObject = null;
  hologram.camera(false);
  if (exam) finishExam();
  if (recording) finishRecording();
  closeRegistration();
  refresh();
  $('seen').textContent = '카메라가 꺼져 있습니다.';
}

const STATES = { none: '손이 보이지 않습니다.', moving: '손이 움직입니다.', still: '손이 멈춰 있습니다.' };

// 카메라의 새 화면이 올 때마다 한 번 돈다.
function look() {
  const video = $('video');
  frame = video.requestVideoFrameCallback(look);
  const started = performance.now();
  const wide = video.videoWidth / video.videoHeight;
  let hands;
  try {
    // 모델의 좌표는 가로와 세로가 각각 0~1이라 비율을 되돌린다.
    hands = recognizer.recognizeForVideo(video, started).landmarks.map((points) => points.map((p) => [p.x * wide, p.y]));
  } catch (e) {
    stopCamera();
    showError(e);
    return;
  }
  const now = performance.now();
  hologram.follow(hands, wide);
  const tracks = track(now, hands);
  if (recording) {
    if (closing) return;
    recording.step(now, hands, now - started);
    setText($('seen'), hands.length ? `손이 ${hands.length}개 보입니다.` : STATES.none);
    showRecording();
    return;
  }
  if (registration) {
    registration.step(now, hands);
    setText($('seen'), hands.length ? `손이 ${hands.length}개 보입니다.` : STATES.none);
    showRegistration();
    return;
  }
  // 모션을 껐거나 확인 창이 떠 있으면 보지 않는다. 그동안 시작한 움직임도 이어지지 않게 새로 시작한다.
  if (!exam && (!$('motionOn').checked || $('confirm').open)) {
    recognize = null;
    setText($('seen'), $('confirm').open ? '확인 창이 떠 있는 동안 모션은 쉽니다.' : '모션이 꺼져 있습니다.');
    return;
  }
  recognize ??= createRecognizer(motions);
  const result = recognize(now, hands);
  setText($('seen'), STATES[result.state]);
  if (exam) {
    if (result.fired) $('did').textContent = `알아봤습니다: ${labelOf(result.fired)}`;
    exam.step(now, result);
    showGuide();
  } else if (result.fired) run(result.fired, '모션', whoMoved(tracks, now, result.startedAt, motions[result.fired]));
}

// 버튼은 무대 아래에 있으므로, 안내가 보이는 곳으로 옮긴다.
function openGuide() {
  $('guide').hidden = false;
  $('guide').scrollIntoView();
}

// ---- 등록 ----

let registration = null;
let registering = null; // 등록하고 있는 기능 id

function startRegistration(id) {
  registering = id;
  registration = createRegistration(id, motions);
  hologram.stop();
  $('did').textContent = '';
  openGuide();
  $('quit').hidden = false;
  showRegistration();
  refresh();
}

function closeRegistration() {
  if (!registration) return;
  registration = null;
  recognize = null;
  hologram.rings(null);
  for (const id of ['guide', 'proceed', 'save', 'again', 'quit']) $(id).hidden = true;
  refresh();
}

function showRegistration() {
  const v = registration.view();
  const name = `"${labelOf(registering)}" 모션`;
  const left = Math.ceil(v.leftMs / 1000);
  const [big, small, proceed] = {
    count: [String(left), `${name} ${v.take}/${TAKES}번째. 손을 화면 안에 들고 기다리세요.`],
    take: ['지금!', `${name} ${v.take}/${TAKES}번째. 모션을 한 번 하세요. 앞뒤로 멈추지 않아도 됩니다. 남은 시간 ${left}초`],
    rejected: ['다시 해 주세요', v.retry ? `${v.reason} 손을 들고 있으면 잠시 뒤 저절로 다시 시작합니다.` : v.reason, '다시 하기'],
    checkReady: ['세 번 모두 됐습니다', '이제 30초 동안 이 모션을 하지 않고 평소처럼 설명해 보세요. 잘못 알아보는지 셉니다.', '검사 시작'],
    check: ['평소처럼 설명하세요', `남은 시간 ${left}초 · 잘못 알아본 수 ${v.wrong}번`],
    decide: [`잘못 알아본 수: ${v.wrong}번`, `평소 설명에서 ${name}을 이만큼 잘못 알아봤습니다. "쓰기"를 눌러야 쓸 수 있습니다.`],
  }[v.phase];
  hologram.rings(v.phase.startsWith('check') || v.phase === 'decide' ? TAKES : v.take - 1);
  setText($('guideBig'), big);
  setText($('guideSmall'), small);
  setText($('proceed'), proceed ?? '');
  $('proceed').hidden = !proceed;
  $('save').hidden = $('again').hidden = v.phase !== 'decide';
}

function saveRegistration() {
  const next = { ...motions, [registering]: registration.samples() };
  closeRegistration();
  setMotions(next);
  $('did').textContent = `"${labelOf(registering)}"에 모션을 등록했습니다.`;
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
  const isTalk = v.target === null;
  const name = isTalk ? '' : labelOf(v.target);
  setText($('proceed'), '준비됐어요');
  $('proceed').hidden = v.phase !== 'ready';
  const count = isTalk ? '' : `모션 ${v.index + 1}/${v.total}`;
  const [big, small] = {
    ready: isTalk
      ? ['상품을 들고 평소처럼 설명할 준비를 하세요', '등록한 모션은 하지 않습니다. 준비되면 "준비됐어요"를 누르세요.']
      : ['상품을 들고 모션을 할 준비를 하세요', '안내가 나오면 그 기능에 등록한 모션을 한 번 하세요. 준비되면 "준비됐어요"를 누르세요.'],
    rest: ['다음 안내를 기다리세요', count],
    go: [`${name}!`, count],
    talk: ['상품을 들고 평소처럼 설명하세요', `남은 시간 ${Math.floor(Math.ceil(v.leftMs / 1000) / 60)}분 ${Math.ceil(v.leftMs / 1000) % 60}초`],
  }[v.phase];
  setText($('guideBig'), big);
  setText($('guideSmall'), small);
}

// 설명은 몇 분 동안 마우스를 만지지 않으므로 화면이 꺼지지 않게 한다. 안 되는 브라우저면 그냥 진행한다.
async function keepAwake() {
  wakeLock = await navigator.wakeLock?.request('screen').catch(() => null);
}

function startExam() {
  exam = createExam();
  hologram.stop();
  recognize = null;
  $('did').textContent = '';
  openGuide();
  $('result').hidden = true;
  showGuide();
  refresh();
  keepAwake();
}

function finishExam() {
  const report = exam.report();
  exam = null;
  recognize = null;
  wakeLock?.release();
  $('guide').hidden = true;
  $('proceed').hidden = true;
  refresh();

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

// ---- 손 기록 ----

let recording = null;
let closing = false; // 남은 것을 저장하는 중인가

// 페이지를 켠 serve.mjs가 private/gesture/의 파일에 쓴다. 다른 곳을 거치지 않는다.
async function send(path, text) {
  const response = await fetch(new URL(path, import.meta.url), { method: 'POST', body: text, signal: AbortSignal.timeout(5000) });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}

function openFile() {
  let name;
  return {
    async start(text) {
      const made = await send('recording', text);
      name = made.name;
      return made.path;
    },
    append: (text) => send(`recording/${name}`, text),
  };
}

function startRecording(plan) {
  const missing = ACTIONS.filter(({ id }) => !motions[id]).map(({ label }) => `"${label}"`);
  if (missing.length) {
    showError(new Problem(`아직 모션을 등록하지 않은 기능이 있어 손 기록을 시작하지 않았습니다: ${missing.join(', ')}\n할 일: 기능 옆의 "모션 등록"으로 먼저 등록한 뒤 다시 누르세요.`));
    $('error').scrollIntoView();
    return;
  }
  $('error').hidden = true;
  recording = createRecording(openFile(), motions, plan);
  hologram.stop();
  $('did').textContent = '';
  openGuide();
  showRecording();
  refresh();
  keepAwake();
}

function showRecording() {
  const v = recording.view();
  if (v.phase === 'done' || v.error) return finishRecording();
  const isTalk = v.target === null;
  const isNew = CANDIDATE_PLAN.targets.includes(v.target);
  const name = isTalk ? '' : isNew ? v.target : `"${labelOf(v.target)}" 모션`;
  const count = isTalk ? '' : `${name} ${v.try}/${v.plan.tries}번째`;
  const left = Math.ceil(v.leftMs / 1000);
  setText($('proceed'), '준비됐어요');
  $('proceed').hidden = v.phase !== 'ready';
  const [big, small] = {
    ready: isTalk
      ? ['상품을 들고 평소처럼 설명할 준비를 하세요', `${v.plan.talkMs / 60000}분 동안 설명합니다. 등록한 세 모션은 하지 않습니다. 준비되면 "준비됐어요"를 누르세요.`]
      : isNew ? [`"다음 상품"의 새 모션을 정하세요: ${name}`, `한 손으로 하고 다른 손에는 상품을 듭니다. 다른 모션들과 다르고 평소 설명에서 하지 않는 움직임이면 됩니다(예: 손목 두 번 뒤집기, 손가락으로 동그라미 그리기, 좌우로 갔다 오기). 한 번이 3초 안에 끝나게 두세 번 연습하세요. "지금!"이 나올 때마다 한 번씩, ${v.plan.tries}번 모두 같은 크기와 빠르기로 합니다. 준비되면 "준비됐어요"를 누르세요.`]
      : [`상품을 들고 ${name}을 할 준비를 하세요`, `"지금!"이 나올 때마다 이 기능에 등록한 모션을 한 번씩, 모두 ${v.plan.tries}번 합니다. 앞뒤로 멈추지 않아도 됩니다. 준비되면 "준비됐어요"를 누르세요.`],
    rest: isTalk && !v.plan.talkMs ? ['곧 끝납니다', ''] : isTalk ? ['곧 시작합니다', '상품을 들고 평소처럼 설명하세요.'] : ['다음 신호를 기다리세요', count],
    go: ['지금!', count],
    talk: ['상품을 들고 평소처럼 설명하세요', `남은 시간 ${Math.floor(left / 60)}분 ${left % 60}초`],
  }[v.phase];
  setText($('guideBig'), big);
  setText($('guideSmall'), small);
}

async function finishRecording() {
  if (closing) return;
  closing = true;
  wakeLock?.release();
  $('proceed').hidden = true;
  setText($('guideBig'), '저장하는 중입니다…');
  setText($('guideSmall'), '');
  refresh();
  const { path, savedMs, finished, error } = await recording.close();
  recording = null;
  recognize = null;
  closing = false;
  refresh();
  const length = `${Math.floor(savedMs / 60000)}분 ${Math.floor(savedMs / 1000) % 60}초`;
  setText($('guideBig'), finished ? '손 기록을 저장했습니다' : '손 기록을 끝까지 하지 못했습니다');
  setText($('guideSmall'), path ? `${finished ? '' : '여기까지는 남아 있습니다. '}${length} 분량: ${path}` : '저장한 것이 없습니다.');
  if (!error) return;
  showError(new Problem(`${path ? '손 기록을 이어서 저장하지 못해 멈췄습니다' : '손 기록 파일을 만들지 못했습니다'}(${error.message}).\n할 일: 페이지를 켠 PowerShell 창에 "node gesture/serve.mjs"가 켜져 있는지와 디스크에 빈 곳이 있는지 확인하고, 이 페이지를 새로 고침한 뒤 "손 기록"을 처음부터 다시 하세요.`));
}

// 기록하는 동안 창을 닫거나 새로 고침하면 브라우저가 한 번 묻는다.
window.addEventListener('beforeunload', (e) => { if (recording) e.preventDefault(); });

// ---- 시작 ----

$('config').textContent = `모션은 ${CONFIG.minMs / 1000}~${CONFIG.maxMs / 1000}초로 합니다. 앞뒤로 멈추지 않아도 됩니다.`;
showProduct();
showEffects();
loadMotions();
buildRows();
refresh();
$('camera').onclick = () => (stream ? stopCamera() : startCamera());
$('effectsOn').onchange = setEffects;
$('exam').onclick = () => (exam ? finishExam() : startExam());
$('record').onclick = () => (recording ? finishRecording() : startRecording(RECORD_PLAN));
$('candidates').onclick = () => startRecording(CANDIDATE_PLAN);
$('proceed').onclick = () => (registration ? registration.next() : (recording ?? exam).ready());
$('save').onclick = saveRegistration;
$('again').onclick = () => startRegistration(registering);
$('quit').onclick = closeRegistration;
$('endNo').onclick = () => $('confirm').close();
$('endYes').onclick = endBroadcast;
