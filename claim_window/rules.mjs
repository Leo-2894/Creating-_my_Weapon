// 분류기 시험 창의 소리 규칙(LC-112). 끄고 켜는 때는 발표용 창(word_mute/rules.mjs)과 같고, 걸린 말을 찾는 일만 서버에 물어본다.
// 화면을 그리는 것은 page.mjs에 있다.

export const CURSE = '욕설·비방';
/** 묶음을 쉬운 말로. */
export const PLAIN = {
  병: '병이 낫는다고 한 말',
  몸: '몸이 달라진다고 한 말',
  원료: '원료의 효과를 부풀린 말',
  추천: '전문가나 유명한 사람이 추천했다고 한 말',
  보장: '효과나 안전을 약속한 말',
  '최고·유일': '최고이거나 하나뿐이라고 한 말',
  [CURSE]: '욕설이나 비방',
  지정어: '지정어',
};

// 241의 SpeechProfanity와 같다. "죄송합니다만 품절이에요"는 사과가 아니다.
const APOLOGY = /(?:(?:죄송|미안)(?:합니다|해요|했습니다|했어요)|사과(?:드립니다|드려요|드리겠습니다|드릴게요|할게요|하겠습니다)|(?:말)?실수(?:했어요|했습니다|했네요|였어요|였습니다|예요|입니다)|(?:잘못말했|말을잘못했)(?:어요|습니다|네요))(?!만|라고|라는|란)/;
const sorry = (text) => text.replace(/\s+/g, '').match(APOLOGY);
export const apologizes = (text) => Boolean(sorry(text));

/** 한 줄이 사과로 끝나는가. 걸린 줄은 어디가 걸렸는지 몰라서, 사과한 뒤에 다른 말을 이으면 풀지 않는다. */
export function endsSorry(text) {
  for (const { index } of [...text.matchAll(/\S+/g)].reverse()) {
    const rest = text.slice(index);
    const said = sorry(rest);
    if (said) return !/\p{L}/u.test(rest.replace(/\s+/g, '').slice(said.index + said[0].length));
  }
  return false;
}

const JOIN_MS = 20_000; // 말이 여러 줄로 나뉠 때, 앞줄과 이어 보는 시간
const FRONTS = 3; // 욕설 목록이 이어 보는 앞줄의 수
export const WAIT_MS = 4_000; // 분류기만 건 말은 문장이 끝나기를 이만큼까지 기다린다
export const HOLD_MS = 3_000; // 바로 이어서 사과해도 경고가 이만큼은 보인다
export const DONE_MS = 10_000; // 켜졌다는 알림과 노란 경고가 보이는 시간
export const LOST_MS = 30_000;

const NOTES = {
  sorry: { host: '소리가 다시 나가요', viewer: '방금 한 말을 사과했어요' },
  host: { host: '소리를 다시 켰어요', viewer: '' },
  lost: { host: '말을 확인하지 못해 소리를 켰어요', viewer: '' },
};

/**
 * 방송 하나의 소리. 바뀔 때마다 changed를 부른다.
 * 둘 다 이을 앞줄들과 이번 줄을 받는다. ask.list는 욕설 목록이나 지정어의 {kinds, loud}를, ask.look은 [이번 줄에서 끝난 문장, 아직 끝나지 않은 문장]의 {kinds, loud, top}을 돌려준다.
 * loud이면 확실한 말이라 소리를 끄고, 아니면 애매한 말이라 쇼호스트에게 경고(soft)만 한다.
 * 목록의 답은 바로 쓰고, 분류기만 걸면 문장이 끝난 뒤에 그 문장의 줄을 모두 붙인 답을 쓴다.
 * 답을 못 받으면 둘 다 null이다.
 */
export class Sound {
  #timers = {};
  #queue = Promise.resolve();

  constructor(changed, ask, now = () => performance.now()) {
    Object.assign(this, { changed, ask, now, tally: { lines: 0, wrong: 0, missed: 0 } });
    this.#clear();
  }

  /** "처음부터". 이보다 먼저 한 말이 늦게 와도 쓰지 않는다. 센 수는 남는다. */
  startOver() {
    this.#clear();
    this.changed();
  }

  #clear() {
    for (const name of Object.keys(this.#timers)) this.#stop(name);
    this.since = this.now();
    this.turn = Symbol();
    this.before = [];
    this.held = null; // 분류기만 걸어서 문장이 끝나기를 기다리는 말
    this.words = [];
    this.soft = []; // 애매한 말의 까닭. 소리는 그대로다
    this.lines = [];
    this.note = null;
    this.trouble = ''; // 분류기(look)나 목록(list)이 답하지 않는다
    this.freedAt = -Infinity;
    this.lastCaught = 0;
  }

  get off() {
    return this.words.length > 0;
  }

  /** 받아 적었거나 직접 친 말 한 줄. at은 말하기 시작한 때다. 답까지 다 쓰면 끝나는 약속을 돌려준다. */
  hear(text, { typed = false, chat = false, at = this.now() } = {}) {
    if (at < this.since) return this.#queue;
    const { turn } = this;
    const said = this.now();
    // 소리를 끈 줄과 그 앞은 잇지 않는다. 앞줄 때문에 새 줄이 또 걸린다. 채팅은 줄마다 쓴 사람이 달라서 잇지 않는다
    const recent = chat ? [] : this.before.filter((front) => said - front.said < JOIN_MS);
    const joined = (cut) => [...recent.slice(recent.findLastIndex(cut) + 1).map((front) => front.text), text];
    const line = { id: ++this.tally.lines, text, typed, said, state: 'wait', kinds: [], loud: false, told: false, top: null, ms: null, chat, held: false, marked: false };
    if (!chat) this.before = [...recent, line];
    this.lines = [...this.lines, line].slice(-5);
    // 목록의 답은 바로 와서, 분류기를 기다리지 않고 먼저 쓴다
    const listed = this.ask.list(joined((front) => front.loud).slice(-FRONTS - 1)).then((found) => {
      if (found && turn === this.turn) this.#caught(line, found);
      return found;
    });
    // 말한 차례대로 묻고 쓴다. 앞줄이 걸렸는지 알아야 어디부터 붙일지 안다
    this.#queue = this.#queue.then(async () => {
      if (turn !== this.turn) return;
      const [found, seen] = await Promise.all([listed, this.ask.look(joined((front) => front.loud || front.told), chat)]);
      if (turn === this.turn) this.#answer(line, found, seen);
    });
    this.changed();
    return this.#queue;
  }

  /** 한꺼번에 넣은 여러 줄. 앞줄의 답이 온 뒤에 다음 줄을 물어, 밀려서 못 보는 줄이 없게 한다. */
  async hearAll(texts, chat = false) {
    const { turn } = this;
    for (const text of texts) {
      if (turn !== this.turn) return;
      await this.hear(text, { typed: true, chat });
    }
  }

  #answer(line, listed, seen) {
    this.trouble = listed === null ? 'list' : seen ? '' : 'look';
    line.state = seen ? 'seen' : 'missed';
    line.ms = this.now() - line.said;
    if (seen) {
      const [done, rest] = seen;
      line.top = [done.top, rest.top].filter(Boolean).sort((a, b) => b[1] - a[1])[0] ?? null;
      if (done.top && !line.chat) this.#settle(); // 기다리던 문장이 끝났다. 붙인 답을 쓴다
      this.#caught(line, done);
      if (done.kinds.length && !rest.top) line.told = true; // 끝난 문장의 답을 냈다. 다음 줄에 붙이면 같은 말이 또 걸린다
      if (rest.top && !line.loud) this.#hold(line, rest);
    }
    // 걸린 말 뒤에 사과했으면 푼다. 이 줄보다 늦게 걸린 말이 있으면 풀지 않는다.
    if (this.off && line.id >= this.lastCaught && (line.loud ? endsSorry(line.text) : apologizes(line.text))) {
      this.#later('release', Math.max(0, this.caughtAt + HOLD_MS - this.now()), () => this.release('sorry'));
    }
    this.changed();
  }

  /** 아직 끝나지 않은 문장의 답. 걸렸으면 4초까지 기다리고, 그때까지 끝나지 않으면 마지막 답으로 정한다. */
  #hold(line, found) {
    if (!this.held && !found.kinds.length) return;
    if (this.held) this.held.line.held = false;
    else this.#later('wait', Math.max(0, line.said + WAIT_MS - this.now()), () => {
      const { line: last, found: answer } = this.held;
      this.#settle();
      last.told = answer.kinds.length > 0; // 끝나지 않은 채로 답을 냈다
      this.#caught(last, answer);
      this.changed();
    });
    line.held = true;
    this.held = { line, found };
  }

  #settle() {
    if (this.held) this.held.line.held = false;
    this.held = null;
    this.#stop('wait');
  }

  #caught(line, { kinds, loud }) {
    if (!kinds.length) return;
    line.kinds = [...new Set([...line.kinds, ...kinds])];
    line.loud ||= loud;
    if (loud) this.#settle();
    // "잘못 걸렸어요"를 누르기 전에 한 말의 답이 늦게 왔거나, 이미 꺼져 있는데 애매한 말이 나왔다. 줄에만 적는다
    if (line.said <= this.freedAt || !loud && this.off) {
      this.changed();
      return;
    }
    this.#stop('soft');
    this.soft = loud ? [] : kinds;
    if (!loud) {
      this.#later('soft', DONE_MS, () => {
        this.soft = [];
        this.changed();
      });
    } else {
      this.#stop('release');
      this.#stop('done');
      this.caughtAt = this.now();
      this.lastCaught = Math.max(this.lastCaught, line.id);
      this.words = [...new Set([...this.words, ...kinds])];
      this.note = null;
    }
    this.changed();
  }

  release(why) {
    if (!this.off) return;
    // 사과로 켤 때는 아직 정하지 않은 말과 그 시계를 남긴다. 그 말이 4초 뒤에도 걸리면 다시 끈다
    if (why !== 'sorry') this.#settle();
    for (const name of ['release', 'done', 'lost']) this.#stop(name);
    if (why === 'host') this.freedAt = this.now();
    this.words = [];
    this.note = NOTES[why];
    this.#later('done', DONE_MS, () => {
      this.note = null;
      this.changed();
    });
    this.changed();
  }

  /** 걸린 줄이면 "잘못 걸었어요", 아니면 "놓쳤어요"를 센다. 다시 누르면 뺀다. */
  mark(line) {
    line.marked = !line.marked;
    this.tally[line.kinds.length ? 'wrong' : 'missed'] += line.marked ? 1 : -1;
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
