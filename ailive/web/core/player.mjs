// 브라우저의 한국어 목소리 이름에서 아는 것. 여기에 없으면 남녀를 모른다.
const KNOWN = { F: /heami|sun-?hi|ji-?min|seo-?hyeon|soon-?bok|yu-?jin|yuna|google|female|여성/i, M: /in-?joon|bong-?jin|gook-?min|hyun-?su|(?<!fe)male|남성/i };
// 서버가 고른 목소리와 같은 성별의 한국어 목소리. 없으면 첫째 것을 쓰고, 높낮이로 맞춘다.
export function pickVoice(all, sex) {
  const ko = all.filter((v) => v.lang.startsWith('ko'));
  const same = ko.find((v) => KNOWN[sex]?.test(v.name));
  const other = !same && ko[0] && KNOWN[sex === 'M' ? 'F' : 'M'].test(ko[0].name);
  return { voice: same ?? ko[0] ?? null, pitch: other ? (sex === 'M' ? 0.6 : 1.4) : 1 };
}
// 목소리를 서버가 정한 시각에 낸다. 화면을 모른다.
export function createPlayer(now, { log = () => {} } = {}) {
  let ctx = null;
  let playing = null; // 지금 내는 소리의 source
  let turn = 0; // 새 말이 오면 앞의 말은 버린다

  function stop() {
    turn += 1;
    try { playing?.stop(); } catch { /* 이미 끝난 소리 */ }
    playing = null;
    globalThis.speechSynthesis?.cancel();
  }

  // 서버가 소리를 만들지 못했을 때 브라우저가 읽는다.
  function read(say, mine) {
    const synth = globalThis.speechSynthesis;
    if (!synth) return;
    setTimeout(() => {
      if (mine !== turn) return;
      const u = new SpeechSynthesisUtterance(say.text);
      u.lang = 'ko-KR';
      Object.assign(u, pickVoice(synth.getVoices(), say.sex));
      u.rate = 1.1;
      synth.speak(u);
      log({ id: say.id, due: say.at, at: now(), by: 'browser' });
    }, Math.max(0, say.at - now()));
  }

  async function play(say) {
    stop();
    const mine = turn;
    if (!ctx || now() > say.at + say.ms) return;
    if (!say.voice) { read(say, mine); return; }
    try {
      const res = await fetch(say.voice);
      if (!res.ok) throw new Error(res.status);
      const sound = await ctx.decodeAudioData(await res.arrayBuffer());
      if (mine !== turn) return;
      const src = ctx.createBufferSource();
      src.buffer = sound;
      src.connect(ctx.destination);
      const late = (now() - say.at) / 1000; // 늦게 들어왔으면 지금 나오는 데서부터 낸다
      if (late < sound.duration) {
        src.start(ctx.currentTime + Math.max(0, -late), Math.max(0, late));
        log({ id: say.id, due: say.at, at: now() + Math.max(0, -late) * 1000 - Math.max(0, late) * 1000, by: 'server' });
      }
      playing = src;
    } catch {
      if (mine === turn) read(say, mine);
    }
  }

  return {
    // 브라우저는 사람이 누른 뒤에만 소리를 낸다. 누른 곳에서 부른다.
    async unlock() { ctx ??= new AudioContext(); await ctx.resume(); },
    get unlocked() { return ctx?.state === 'running'; },
    play,
    stop,
  };
}
