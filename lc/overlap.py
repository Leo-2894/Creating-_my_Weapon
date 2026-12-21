"""겹쳐 자르기(LC-30): 길이 max_buffer초 조각을 앞 조각과 overlap초 겹쳐 받아쓰고, 겹친 말을 단어 시각으로 한 번만 남긴다.

말이 끊기지 않아 강제로 자를 때만 겹친다. 조각의 마지막 overlap/2초에 든 단어는 잘렸을 수 있어 바로 내지 않고(held)
다음 조각의 것을 쓴다. 두 조각이 같은 단어의 시각을 다르게 적어도 빠지거나 두 번 남지 않게, 시각만으로 가르지 않고
겹친 부분을 글자끼리 맞춰(align) 이미 낸 글자 다음부터 잇는다. 무음으로 닫힌 조각은 남기지 않고 모두 낸다.
"""
from .compare import normalize

SAME_S, DIFF_S = 0.8, 0.25  # 같은 글자·다른 글자를 한 자리로 볼 수 있는 시각 차이(초)
GAP_COST, TIME_COST = 0.7, 0.5  # 짝 없는 글자의 벌점, 시각 차이 1초의 벌점


def _chars(words):
    """[(글자 가운데 시각, 글자, 단어 번호)]. 단어 안의 글자는 시간을 고르게 나눠 갖는다."""
    out = []
    for i, (s, e, text) in enumerate(words):
        t = normalize(text)
        out += [(s + (k + 0.5) * (e - s) / len(t), c, i) for k, c in enumerate(t)]
    return out


def align(a, b):
    """두 글자열을 차례를 지키며 맞춘다. 반환: a의 글자 번호 → b의 글자 번호.
    b보다 먼저 나온 a의 앞부분과 a 뒤에 새로 나온 b의 끝부분은 짝이 없는 것이 당연하므로 벌점을 주지 않는다."""
    n, m = len(a), len(b)
    if not n or not m:
        return {}
    lost = [0.0 if x[0] < b[0][0] - DIFF_S else GAP_COST for x in a]
    cost = [[j * GAP_COST for j in range(m + 1)]] + [[0.0] * (m + 1) for _ in a]
    step = [[2] * (m + 1)] + [[1] * (m + 1) for _ in a]
    for i in range(1, n + 1):
        cost[i][0] = cost[i - 1][0] + lost[i - 1]
        for j in range(1, m + 1):
            same, dt = a[i - 1][1] == b[j - 1][1], abs(a[i - 1][0] - b[j - 1][0])
            pair = (0.0 if same else 1.0) + TIME_COST * dt if dt <= (SAME_S if same else DIFF_S) else float("inf")
            opts = (cost[i - 1][j - 1] + pair, cost[i - 1][j] + lost[i - 1], cost[i][j - 1] + GAP_COST)
            step[i][j] = opts.index(min(opts))
            cost[i][j] = min(opts)
    out, i, j = {}, n, min(range(m + 1), key=cost[n].__getitem__)
    while i and j:
        k = step[i][j]
        if k == 0:
            out[i - 1] = j - 1
        i, j = i - (k != 2), j - (k != 1)
    return out


class Joiner:
    """조각마다 push(단어)를 부르면 새로 낼 단어만 돌려준다. 단어: (start, end, 글)."""

    def __init__(self, overlap):
        self.overlap, self.tail, self.held, self.seen, self.dropped = overlap, [], [], 0.0, 0

    def push(self, words, t1, forced):
        """words: 이번 조각의 단어, t1: 조각의 끝. forced면 끝 부분을 다음 조각에 맡긴다."""
        words = self._new_part([w for w in words if normalize(w[2])])
        i = len(words)
        if forced:
            i = next((k for k, (s, e, _) in enumerate(words) if (s + e) / 2 >= t1 - self.overlap / 2), i)
            while i < len(words) and words[i][0] < t1 - self.overlap:  # 다음 조각에 앞부분이 없는 긴 단어는 지금 낸다
                i += 1
        out, self.held, self.seen = words[:i], words[i:], t1
        self.tail = [w for w in (self.tail + out)[-20:] if w[1] > t1 - self.overlap - SAME_S] if forced else []
        return out

    def flush(self):
        """이어질 말이 없다: 맡겨 둔 단어를 낸다."""
        out, self.held, self.tail = self.held, [], []
        return out

    def _new_part(self, words):
        """이미 낸 글자에 해당하는 앞부분을 뗀다."""
        if not self.tail and not self.held:
            return words
        a, b = _chars(self.tail + self.held), _chars(words)
        head = b[:next((k for k, x in enumerate(b) if x[0] > self.seen + SAME_S), len(b))]
        pairs = align(a, head)
        done = lambda i: a[i][2] < len(self.tail)
        end = self.tail[-1][1] if self.tail else float("-inf")
        cut = max((j + 1 for i, j in pairs.items() if done(i) and (a[i][1] == b[j][1] or b[j][0] <= end)), default=0)
        held = {j for i, j in pairs.items() if not done(i)}
        t0, first = self.seen - self.overlap, [k for k, x in enumerate(b) if x[2] == b[0][2]] if b else []
        if (first and not held & set(first) and not any(a[i][1] == b[j][1] for i, j in pairs.items() if j in first)
                and words[0][0] <= t0 + 0.15 and b[first[-1]][0] <= end + 0.15 and any(s < t0 < e for s, e, _ in self.tail)):
            cut = max(cut, len(first))  # 이미 낸 단어의 가운데서 조각이 시작돼 뒷부분만 다르게 들은 것이다
        while cut < len(b) and cut not in held:  # 짝이 없으면 시각으로 가른다. 손대지 않은 단어는 가운데 시각으로 통째로 정한다
            whole = [k for k, x in enumerate(b) if x[2] == b[cut][2]]
            if whole[0] < cut or held & set(whole):
                whole = [cut]
            if sum(b[k][0] for k in whole) / len(whole) > end:
                break
            cut += len(whole)
        self.dropped += len({x[2] for x in b[:cut]})
        out = []
        for i, (s, e, text) in enumerate(words):
            n = len(normalize(text))
            gone = sum(x[2] == i for x in b[:cut])
            if gone == 0:
                out.append((s, e, text))
            elif gone < n:  # 앞 조각이 '나무', 이번 조각이 '나무의자'으로 적은 경우: 남은 글자만 낸다
                out.append((s + (e - s) * gone / n, e, _skip(text, gone)))
        if self.held and not held and not any(s < self.seen for s, _, _ in out):  # 맡겨 둔 말을 이번 조각이 통째로 놓쳤다
            out = self.held + out
        return out


def _skip(text, n):
    """앞에서 글자·숫자 n개를 뗀다(normalize 기준)."""
    for k, c in enumerate(text):
        if n == 0:
            return text[k:]
        n -= len(normalize(c))
    return ""


def stream(engine, duration, clock, subs, chunk=0.5, min_silence=0.3, max_buffer=3.0, overlap=1.0):
    """stt.stream과 같은 방식으로 진행하되 강제로 자른 조각은 overlap초 겹친다. 반환: (받아쓰기 계산 시간, 겹쳐서 뺀 단어 수)."""
    joiner, start, t, busy = Joiner(overlap), 0.0, 0.0, 0.0

    def emit(words):
        if words:
            subs.append({"start": words[0][0], "end": words[-1][1], "text": "".join(w[2] for w in words).strip(), "confirmed_at": clock.now()})

    while t < duration:
        t = min(t + chunk, duration)
        clock.wait_until(t)
        speech = engine.vad(start, t)
        closed = [e for s, e in speech if e <= t - min_silence]
        forced = False
        if t >= duration:
            cut = t
        elif closed:
            cut = closed[-1]
        elif t - start >= max_buffer:
            cut, forced = t, True
        else:
            if not speech:
                emit(joiner.flush())
                start = max(start, t - min_silence)
            continue
        if cut <= joiner.seen:  # 앞 조각이 이미 끝까지 들은 말이다. 더 짧게 다시 받아쓰지 않는다
            emit(joiner.flush())
            start = max(start, cut)
            continue
        c0 = clock.now()
        words = engine.transcribe_words(start, cut)
        busy += clock.now() - c0
        emit(joiner.push(words, cut, forced))
        start = cut - overlap if forced else cut
    emit(joiner.flush())
    return busy, joiner.dropped


def repeated_words(subs):
    """이어진 두 자막의 이음매에서 앞 자막의 끝과 뒤 자막의 처음이 같은 단어 수. 원래 두 번 한 말도 세므로 '의심' 수다."""
    total = 0
    for x, y in zip(subs, subs[1:]):
        if y["start"] - x["end"] >= 1.0:
            continue
        a, words = normalize(x["text"]), [w for w in map(normalize, y["text"].split()) if w]
        b = "".join(words)
        n = max((k for k in range(1, min(len(a), len(b)) + 1) if a[-k:] == b[:k]
                 and (k > 1 or (words[0] == b[:1] and normalize(x["text"].split()[-1]) == b[:1]))), default=0)
        used = 0
        for w in words:
            if used >= n:
                break
            used, total = used + len(w), total + 1
    return total
