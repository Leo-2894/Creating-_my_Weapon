// 지정 단어를 찾고, 소리를 끄고 켜는 때를 정한다. 화면을 그리는 것은 page.mjs에 있다.
// 끄고 켜는 규칙은 팀 PR 241(커밋 4b218003)과 같다.

/** 말하면 소리를 끄는 말. 여기만 고치면 된다. */
export const WORDS = ['나쁜말'];

// 단어 뒤에 붙어도 그 단어인 말. "나쁜말투", "나쁜말씀"은 다른 말이다.
const ENDS = '(?![가-힣])|이|가|은|는|을|를|도|만|의|에|로|와|과|랑|야|요|들|같|뿐|대로|처럼|까지|부터|조차|마저|밖에|보다|하|했|해|할|한|임|입|인';
const PATTERN = new RegExp(`(?<![가-힣])(?:${WORDS.map((w) => [...w].join('\\s*')).join('|')})(?=${ENDS})`, 'g');

/** 글에서 걸린 말과 그 자리. 다른 방법(분류기)으로 바꾸려면 이 함수만 바꾼다. */
export function find(text) {
  return [...text.matchAll(PATTERN)].map((m) => ({ word: m[0].replace(/\s/g, ''), start: m.index, end: m.index + m[0].length }));
}

// 241의 SpeechProfanity와 같다. "죄송합니다만 품절이에요"는 사과가 아니다.
const APOLOGY = /(?:(?:죄송|미안)(?:합니다|해요|했습니다|했어요)|사과(?:드립니다|드려요|드리겠습니다|드릴게요|할게요|하겠습니다)|(?:말)?실수(?:했어요|했습니다|했네요|였어요|였습니다|예요|입니다)|(?:잘못말했|말을잘못했)(?:어요|습니다|네요))(?!만|라고|라는|란)/;
export const apologizes = (text) => APOLOGY.test(text.replace(/\s+/g, ''));

const JOIN_MS = 20_000; // 받아쓰기가 "나쁜"과 "말"을 두 줄로 나눌 때, 앞줄과 이어 보는 시간
export const HOLD_MS = 3_000; // 바로 이어서 사과해도 경고가 이만큼은 보인다
export const DONE_MS = 10_000;
export const LOST_MS = 30_000;

const NOTES = {
  sorry: { host: '소리가 다시 나가요', viewer: '방금 한 말을 사과했어요' },
  host: { host: '소리를 다시 켰어요', viewer: '' },
  lost: { host: '말을 확인하지 못해 소리를 켰어요', viewer: '' },
};

/** 방송 하나의 소리. 바뀔 때마다 changed를 부른다. */
export class Sound {
  #before = { text: '', at: -Infinity };
  #timers = {};

  constructor(changed, now = () => performance.now()) {
    this.changed = changed;
    this.now = now;
    this.#clear();
  }

  /** "처음부터". 이보다 먼저 한 말이 늦게 와도 쓰지 않는다. */
  startOver() {
    this.#clear();
    this.changed();
  }

  #clear() {
    for (const name of Object.keys(this.#timers)) this.#stop(name);
    this.#before = { text: '', at: -Infinity };
    this.since = this.now();
    this.words = [];
    this.lines = [];
    this.note = null;
  }

  get off() {
    return this.words.length > 0;
  }

  /** 받아 적었거나(typed=false) 직접 친(typed=true) 말 한 줄. at은 말하기 시작한 때다. */
  hear(text, { typed = false, at = this.now() } = {}) {
    if (at < this.since) return;
    const joins = !typed && this.now() - this.#before.at < JOIN_MS;
    const front = joins ? `${this.#before.text} ` : '';
    const found = find(front + text)
      .filter((each) => each.end > front.length)
      .map((each) => ({ ...each, start: Math.max(0, each.start - front.length), end: each.end - front.length }));
    if (!typed) this.#before = { text, at: this.now() };
    this.lines = [...this.lines, { text, typed, found }].slice(-6);

    if (found.length) {
      this.#stop('release');
      this.#stop('done');
      this.caughtAt = this.now();
      this.words = [...new Set([...this.words, ...found.map((each) => each.word)])];
      this.note = null;
    }
    // 걸린 말 뒤에 이어서 사과했으면 푼다. 사과한 뒤에 또 걸리는 말을 했으면 풀지 않는다.
    if (this.off && apologizes(text.slice(found.at(-1)?.end ?? 0))) {
      this.#later('release', Math.max(0, this.caughtAt + HOLD_MS - this.now()), () => this.release('sorry'));
    }
    this.changed();
  }

  release(why) {
    if (!this.off) return;
    for (const name of Object.keys(this.#timers)) this.#stop(name);
    this.words = [];
    this.note = NOTES[why];
    this.#later('done', DONE_MS, () => {
      this.note = null;
      this.changed();
    });
    this.changed();
  }

  /** 받아쓰기를 듣고 있는가. 꺼진 동안 끊기면 사과를 들을 수 없어 30초 뒤에 켠다. */
  listening(on) {
    if (on) this.#stop('lost');
    else if (this.off) this.#later('lost', LOST_MS, () => this.release('lost'));
  }

  #later(name, ms, act) {
    this.#stop(name);
    this.#timers[name] = setTimeout(act, ms);
  }

  #stop(name) {
    clearTimeout(this.#timers[name]);
    delete this.#timers[name];
  }
}
