// 화면에서 쓰는 셈과 안내 글. 화면을 그리는 것은 index.html에 있다.
export const RATE = 16000;

/** 고른 파일을 16kHz 한 채널 16비트 소리로 바꾼다. 읽지 못하면 오류를 낸다. */
export async function readSound(file, Context = AudioContext) {
  const context = new Context({ sampleRate: RATE });
  try {
    const sound = await context.decodeAudioData(await file.arrayBuffer());
    if (!sound.length) throw new Error('빈 소리');
    const channels = Array.from({ length: sound.numberOfChannels }, (_, i) => sound.getChannelData(i));
    return Int16Array.from({ length: sound.length }, (_, i) => {
      const mixed = channels.reduce((sum, c) => sum + c[i], 0) / channels.length;
      return Math.max(-1, Math.min(1, mixed)) * 32767;
    });
  } finally {
    context.close();
  }
}

export const clock = (s) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`;
const length = (s) => (s >= 60 ? `${Math.floor(s / 60)}분 ` : '') + `${Math.floor(s % 60)}초`;

export const spent = ({ used, limit, rate }) =>
  `지금까지 ${length(Math.ceil(used))} 씀(약 ${(used * rate).toFixed(3)}달러), ${length(Math.floor(Math.max(0, limit - used)))} 남음`;

/** 시작하기 전의 안내. ok가 거짓이면 시작하지 않는다. */
export function before(seconds, { used, limit, rate, least, broken }) {
  const need = Math.max(least, Math.ceil(seconds));
  const about = `길이 ${length(Math.ceil(seconds))}, 예상 금액 약 ${(need * rate).toFixed(3)}달러.`;
  if (broken) return { ok: false, text: '쓴 시간을 적은 파일을 읽지 못해 시작할 수 없어요.' };
  if (used + need > limit) return { ok: false, text: `${about} 남은 시간보다 길어서 시작할 수 없어요. 더 짧은 파일을 골라 주세요.` };
  const short = seconds < least ? ` ${least}초보다 짧은 소리도 ${least}초 요금이 들어요.` : '';
  return { ok: true, text: `${about}${short} 끝까지 듣는 데 ${length(Math.ceil(seconds))}쯤 걸려요.` };
}

/** 끝난 뒤의 안내. 끝까지 확인했을 때만 "걸린 말 없음"이라고 한다. */
export function result({ state, why, seconds }, { lines, end, warn }) {
  const found = `방송 끝남 ${end}건, 경고만 ${warn}건`;
  if (state === 'failed') {
    return { tone: 'bad', title: '끝까지 확인하지 못했어요', text: `${why}${end + warn ? ` 그 전까지 ${found}.` : ''}` };
  }
  if (state === 'stopped') {
    return { tone: 'bad', title: `도중에 멈췄어요. ${length(seconds)}까지만 들었어요`, text: `${end + warn ? `${found}.` : '들은 데까지는 걸린 말이 없어요.'} 나머지는 확인하지 않았어요.` };
  }
  if (!lines) {
    return { tone: 'bad', title: '받아 적은 말이 없어요', text: '말이 없는 파일이거나 말을 알아듣지 못했어요. 걸린 말이 있는지는 확인하지 못했어요.' };
  }
  if (end + warn) return { tone: 'found', title: found, text: '끝까지 들었어요.' };
  return { tone: 'good', title: '걸린 말 없음', text: '끝까지 들었어요. 받아쓰기가 잘못 적거나 빠뜨린 말은 알 수 없어요.' };
}
