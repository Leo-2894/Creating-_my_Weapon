"""한 말에서 바꿔 쓴 욕을 원래 꼴로 되돌려 목록과 견주고, 한 줄을 문장으로 나눈다(LC-115, LC-116, LC-117, LC-123, LC-132).

학습, 기준 정하기, 시험, 창이 모두 이 파일을 쓴다. 표준 라이브러리만 쓴다.
욕 낱말은 여기에 적지 않는다. private의 낱말 파일(load가 읽는 JSON)에 있다.
"""
import itertools
import json
import re
import unicodedata
from functools import lru_cache
from pathlib import Path

CHO, JUNG, JONG = "ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ", "ㅏㅐㅑㅒㅓㅔㅕㅖㅗㅘㅙㅚㅛㅜㅝㅞㅟㅠㅡㅢㅣ", " ㄱㄲㄳㄴㄵㄶㄷㄹㄺㄻㄼㄽㄾㄿㅀㅁㅂㅄㅅㅆㅇㅈㅊㅋㅌㅍㅎ"
PAIR = {"ㅏㅣ": "ㅐ", "ㅓㅣ": "ㅔ", "ㅑㅣ": "ㅒ", "ㅕㅣ": "ㅖ", "ㅡㅣ": "ㅢ", "ㅜㅣ": "ㅟ", "ㅗㅣ": "ㅚ", "ㅗㅏ": "ㅘ", "ㅜㅓ": "ㅝ"}
SPLIT = {"ㅄ": "ㅂㅅ", "ㄳ": "ㄱㅅ", "ㄵ": "ㄴㅈ", "ㄶ": "ㄴㅎ", "ㄺ": "ㄹㄱ", "ㄻ": "ㄹㅁ", "ㄼ": "ㄹㅂ", "ㄽ": "ㄹㅅ", "ㅀ": "ㄹㅎ"}
# 모양이나 읽는 소리가 비슷한 글자. 빈 글은 그냥 끼운 것으로 보고 뺀다
LOOKS = {"1": ["", "ㅣ", "일"], "l": ["ㅣ", ""], "i": ["ㅣ", ""], "|": ["ㅣ", ""], "!": ["", "ㅣ"], "/": ["", "ㅣ"], "0": ["", "ㅇ"], "o": ["ㅇ", ""], "@": ["", "ㅇ"],
         "8": ["팔", ""], "2": ["", "이"], "4": ["", "사"], "7": ["ㄱ", ""], "c": ["씨", ""], "z": ["ㅈ", ""], "g": ["ㅈ", "ㄱ", "지"], "j": ["ㅈ", ""], "s": ["ㅅ", ""], "b": ["ㅂ", ""],
         "h": ["ㅐ", "ㅎ", ""], "r": ["ㅏ", "ㄱ", "ㄹ"], "t": ["ㅏ", "ㅜ", ""], "k": ["ㅋ", "ㅏ", ""], "e": ["ㅌ", ""], "f": ["ㄹ", ""], "n": ["ㄴ", ""], "u": ["ㅜ", ""], "^": ["", "ㅅ"],
         "人": ["ㅅ"], "入": ["ㅅ"], "口": ["ㅁ"], "己": ["ㄹ"], "乙": ["ㄹ", "을"], "ㅡ": ["ㅡ", ""], "-": ["", "ㅡ"], "一": ["ㅡ", "일"], "丨": ["ㅣ"], "ト": ["ㅏ"], "卜": ["ㅏ", "복"], "十": ["십"], "ス": ["ㅈ"], "フ": ["ㄱ"],
         "\ue000": ["ㄲ"], "\ue001": ["ㄴ"], "3": ["", "삼"], "5": ["", "오"], "6": ["", "육"], "9": ["", "구"]}
for sound, letters in {"시": "市時詩示是始視施侍屍矢", "발": "發髮拔跋鉢発", "병": "病甁兵丙餠並瓶", "신": "新神信身申臣辛腎", "지": "地之知紙志止", "개": "開個改犬介蓋", "새": "鳥", "년": "年", "놈": "者",
                       "미": "美米未味迷", "친": "親", "존": "存尊", "나": "那羅奈", "씨": "氏", "팔": "八", "염": "炎染", "등": "等登燈", "창": "窓昌倉", "족": "足族", "구": "九", "애": "愛", "금": "金", "마": "馬魔", "니": "尼", "쌍": "雙双", "사": "四", "대": "大", "자": "子"}.items():
    LOOKS.update(dict.fromkeys(letters, [sound]))
WAYS, WINDOW, LINES = 48, 4, 4
WORDS = "words2.json"  # 분류기 폴더의 낱말 파일

VOWELS = {"ㅏ": "ㅏㅑㅓㅕㅘ", "ㅑ": "ㅑㅏㅕ", "ㅓ": "ㅓㅕㅏㅝ", "ㅕ": "ㅕㅓㅑㅠㅛㅡㅐㅔㅖㅣㅝㅜ", "ㅗ": "ㅗㅛㅜㅠㅘ", "ㅜ": "ㅜㅠㅗㅡ", "ㅡ": "ㅡㅜㅓㅢ", "ㅣ": "ㅣㅟㅡㅢㅠㅜ", "ㅐ": "ㅐㅔㅖㅒㅚㅙㅞ", "ㅔ": "ㅔㅐㅖㅒㅚㅙㅞ"}
FIRST = {c: g for g in ("ㄱㄲㅋ", "ㄷㄸㅌ", "ㅂㅃㅍ", "ㅅㅆ", "ㅈㅉㅊ") for c in g}
LAST = {c: g for g in ("ㄱㄲㅋ", "ㅅㅆㅈㅊㅌㄷㅎ", "ㅂㅍ") for c in g}


def cut(ch):
    """글자를 첫소리, 가운뎃소리, 끝소리로. 한글 음절이 아니면 None."""
    n = ord(ch) - 0xAC00
    return (CHO[n // 588], JUNG[n % 588 // 28], JONG[n % 28].strip()) if 0 <= n < 11172 else None


def glue(i, v, f=""):
    return chr(0xAC00 + CHO.index(i) * 588 + JUNG.index(v) * 28 + (JONG.index(f) if f else 0))


@lru_cache(65536)
def like(a, b):
    """a가 b를 소리 나는 대로 바꿔 쓴 글자인가."""
    if a == b:
        return True
    x, y = cut(a), cut(b)
    return bool(x and y and (x[0] == y[0] or x[0] in FIRST.get(y[0], "")) and x[1] in VOWELS.get(y[1], y[1]) and (x[2] == y[2] or x[2] != "" and x[2] in LAST.get(y[2], "")))


def compose(text, attach=True):
    """나눠 적은 자모를 글자로 모은다. attach이면 받침 없는 글자 뒤의 홀소리 없는 자음을 받침으로 붙인다."""
    out, now = [], None  # now = [첫소리, 가운뎃소리, 끝소리]

    def flush():
        nonlocal now
        if now:
            out.append(glue(*now) if now[1] else now[0])
        now = None
    for n, ch in enumerate(text):
        after = text[n + 1:n + 2]
        if cut(ch):
            flush()
            now = [*cut(ch)]
        elif ch in JUNG:
            if now and not now[1]:
                now[1] = ch
            elif now and not now[2] and (now[1] == ch or now[1] + ch in PAIR):
                now[1] = PAIR.get(now[1] + ch, now[1])
            else:
                flush()
                out.append(ch)
        elif ch in CHO:
            if attach and now and now[1] and not now[2] and ch in JONG and ch not in "ㅋㅎ" and after not in set(JUNG):
                now[2] = ch
            elif now and now[2] == ch and after not in set(JUNG):
                pass  # 끝소리를 늘려 쓴 것
            else:
                flush()
                now = [ch, "", ""]
        else:
            flush()
            out.append(ch)
    flush()
    return "".join(out)


def shrink(text):
    """늘려 쓴 글자를 줄인다. 같은 홀소리가 이어지는 글자와 되풀이한 글자를 하나로 본다."""
    out = []
    for ch in text:
        a, b = cut(out[-1]) if out else None, cut(ch)
        if a and b and b[0] == "ㅇ" and (b[1] == a[1] or b[1] in VOWELS.get(a[1], "") and b[2]) and (not a[2] or a[2] == b[2]):
            out[-1] = glue(a[0], a[1], b[2] or a[2])
        elif not out or out[-1] != ch:
            out.append(ch)
    return "".join(out)


def flow(text):
    """뒷글자의 첫소리와 같은 받침을 뗀다."""
    out = list(text)
    for n in range(len(out) - 1):
        a, b = cut(out[n]), cut(out[n + 1])
        if a and b and a[2] and a[2] == b[0]:
            out[n] = glue(a[0], a[1])
    return "".join(out)


@lru_cache(4096)
def ways(token):
    """낱말 하나를 되돌린 꼴들. 적힌 그대로가 맨 앞이다."""
    # 낱자까지 바꾸면 자모가 다른 글자가 되므로 낱자는 그대로 둔다
    text = "".join(SPLIT.get(c, c) if "ㄱ" <= c <= "ㅣ" else unicodedata.normalize("NFKC", c).lower() for c in token).replace("77", "\ue000")
    if re.match(r"\d+(시|병|개|씨|발|지|년)|\d{2}", text):  # "3시", "2병", "60정"은 수다
        return (text,)
    if not re.search(r"[가-힣ㄱ-ㅎ]", text):
        return (text,)
    core = text.strip("".join(chr(n) for n in range(33, 127) if not chr(n).isalnum()) + "…~!?.,·")
    laughs = re.sub(r"(?<=.)[ㅋㅎㅠㅜ]{1,}", "", core)
    found = dict.fromkeys([text, core])
    for base in dict.fromkeys([core, laughs]):
        choices = [LOOKS.get(c, [c] if re.match(r"[가-힣ㄱ-ㅣ]", c) else [""]) for c in base]
        plain = "".join(c for c in base if re.match(r"[가-힣ㄱ-ㅣ]", c))
        for made in itertools.chain([plain], map("".join, itertools.islice(itertools.product(*choices), WAYS))):
            for attach in (True, False):
                whole = compose(made, attach)
                found.update(dict.fromkeys([whole, shrink(whole), flow(whole)]))
    return tuple(f for f in found if f)


class Curses:
    """바꿔 쓴 욕을 찾는다. words는 낱말 파일의 내용이다."""

    def __init__(self, words):
        self.exact = {w for w in words["exact"]}
        self.first = {"".join(SPLIT.get(c, c) for c in w) for w in words["first"]}  # 첫소리만 적은 욕
        self.sound = words["sound"]  # 소리를 바꿔 써도 알아볼 욕
        self.free = tuple(words["free"])  # 뒤에 무엇이 붙어도 욕인 말
        self.alone = set(words["alone"])  # 다른 말의 앞부분이기도 해서, 따로 떨어져 있을 때만 욕인 말
        self.order = re.compile(words["order"])  # 줄 전체가 이 말일 때만 거는 말(나가라는 말 등)
        self.must = re.compile(words["must"])  # 그 가운데 명령으로만 쓰는 꼴. 앞줄과 상관없이 건다
        self.phrase = re.compile(f"(?:^| )(?:{words['phrase']})")  # 혼자서는 멀쩡한 말이지만 뒤나 앞의 말과 함께면 욕인 말
        self.call = re.compile(words["call"])  # 그 앞뒤에 붙을 수 있는 부르는 말과 "빨리" 같은 말
        self.carry = re.compile(words["carry"])  # 앞줄이 이 말로 끝나면 다음 줄로 이어지는 말이다("제일 잘 / 나가")
        self.parent = re.compile(words["parent"])  # 부르는 말과 부모를 낮춰 부르는 말이 이어진 것
        self.mild = re.compile(words["mild"])  # 짜증 내는 약한 말. 소리는 끄지 않고 경고만 한다
        self.person = re.compile(words["person"])  # 사람을 낮춰 부르는 말. 약한 말과 같이 쓰면 혼잣말이 아니다
        self.surname = words["surname"]
        self.pairs = set(words["pairs"])  # 온전한 낱말로 이루어졌지만 이으면 욕인 말
        self.allowed = tuple(words["allowed"])
        self.known = set(words["known"])  # 온전한 낱말
        self.front = re.compile(f"(?:{words['front']})?")
        self.end = re.compile(f"(?:{words['end']})")
        self.lead = re.compile(f"(?:{words['lead']})")  # 이 말 뒤의 한 글자는 욕의 조각일 수 있다
        self.count = re.compile(words["count"])  # 수나 그릇처럼 뒤에 "시", "병", "개"가 이어지는 말
        self.josa = re.compile(words["josa"])
        self.long = max(map(len, [*self.exact, *self.sound]))

    def whole(self, piece):
        """두 글자가 넘는 온전한 낱말인가. 토씨를 떼고 본다."""
        piece = re.sub(r"[^가-힣]", "", piece)
        return any(len(p) >= 2 and p in self.known for p in {piece, *(piece[:m.start()] for m in self.josa.finditer(piece))})

    def _fits(self, text, sound, free=True):
        """욕으로 시작하고 끝이 욕의 말끝인가. (시작, 끝) 자리를 돌려준다."""
        if text.startswith(self.allowed):
            return
        for start in {0, self.front.match(text).end()}:
            rest = text[start:]
            for n in range(2, min(self.long, len(rest)) + 1):
                head, tail = rest[:n], rest[n:]
                good = head in self.exact
                if not good and sound and head not in self.known:
                    good = any(len(w) == n and self._same(head, w) for w in self.sound)
                if good and (self.end.fullmatch(tail) or free and head in self.free):
                    yield start, start + n

    @staticmethod
    def _same(head, word):
        """소리가 비슷한가. 첫소리만 남긴 글자가 섞였으면 나머지는 똑같아야 한다."""
        if any(a in CHO for a in head):
            return any(map(cut, head)) and all(a == cut(b)[0] if a in CHO else a == b for a, b in zip(head, word))
        return all(map(like, head, word))

    def _sounds(self, text):
        """첫소리만 적은 욕."""
        found = re.match(r"(?:[가-힣]{0,2}?)([ㄱ-ㅎ]+)", text)
        if not found:
            return False
        run = re.sub(r"(.)\1+", r"\1", re.sub(r"(?<=.)[ㅋㅎ]+$", "", found[1]))
        return any(re.fullmatch(f"(?:{re.sub(r'(.)\1+', r'\1', w)})+|{w}", run) for w in self.first)

    def _alone(self, text):
        text = re.sub(r"(.)\1+", r"\1", text)
        return any(text.startswith(w) and (text == w or self.end.fullmatch(text[len(w):])) for w in self.alone)

    def _called(self, token):
        """부르는 말인가. 모르는 세 글자가 성으로 시작하거나, 이름 뒤에 "아"나 "야"가 붙으면 이름으로 본다."""
        if self.call.fullmatch(token):
            return True
        if self.whole(token) or token in self.known:
            return False
        name = token[:-1]
        if len(name) in (2, 3) and token[-1] in "아야" and cut(name[-1]) and bool(cut(name[-1])[2]) == (token[-1] == "아") and name not in self.known:
            return len(name) == 2 or name[0] in self.surname
        return len(token) == 3 and token[0] in self.surname and token[-1] not in "이가는을를에만"  # "전등이 꺼져"의 앞말은 이름이 아니다

    @staticmethod
    def _bare(line):
        return [t for t in (re.sub(r"[ㅋㅎㅠㅜㅡ\W\d_]", "", t) for t in apart(line).split()) if t]

    def ordered(self, lines):
        """마지막 줄 전체가 나가라거나 죽으라는 말뿐인가. 부르는 말, 웃음, 문장 부호는 빼고 본다."""
        bare = [self._bare(line) for line in lines[-2:]]
        tokens = bare[-1]
        if not 0 < len(tokens) <= 6:
            return False
        order = self.must if len(bare) > 1 and bare[0] and self.carry.fullmatch(bare[0][-1]) else self.order
        for i, j in itertools.combinations(range(len(tokens) + 1), 2):
            whole = "".join(tokens[i:j])
            if any(self.order.fullmatch(w) and order.fullmatch(w) for w in (whole, shrink(compose(whole)))) and all(map(self._called, tokens[:i] + tokens[j:])):
                return True
        return False

    def one(self, token):
        raw = re.sub(r"[^가-힣]", "", token)
        if raw.startswith(self.allowed):
            return False
        if raw == token and self.whole(token):
            return any(token.startswith(w) for w in self.exact) and not token.startswith(self.allowed)
        return any(self._sounds(w) or self._alone(w) or any(True for _ in self._fits(w, True)) for w in ways(token))

    def _split_ok(self, tokens, i, crossing):
        """나뉜 조각으로 볼 수 있는가. 조각이 온전한 말이거나 앞말이 수, 그릇, 이름이면 아니다."""
        before = tokens[i - 1] if i and tokens[i - 1][1] == tokens[i][1] else None
        if before is None:
            return True
        word = re.sub(r"[^\w]", "", before[0])
        if self.count.search(word):
            return False
        return bool(self.lead.fullmatch(word)) or not crossing and len(word) > 4

    def spaced(self, tokens, i, j):
        """tokens[i:j]를 붙이면 욕인가. 모든 조각이 욕에 들어가야 한다."""
        pieces = tokens[i:j]
        crossing = pieces[0][1] != pieces[-1][1]
        letters = [re.sub(r"[^가-힣ㄱ-ㅣ]", "", p[0]) for p in pieces]
        paired = not crossing and any("".join(letters).startswith(w) and self.end.fullmatch("".join(letters)[len(w):]) for w in self.pairs)
        if paired:
            return True
        if any(map(self.whole, letters)):
            return False
        if j - i == 2 and letters[1] == "새끼" and not (crossing and i == 0) and not (i and tokens[i - 1][0] in ("야", "아", "이런", "저런", "미친")):
            return False  # "개 새끼 고양이"
        jamo = "".join(letters)
        if len(jamo) >= 2 and all(c in CHO for c in jamo):
            return self._sounds(jamo)
        if not self._split_ok(tokens, i, crossing):
            return False
        for made in itertools.islice(itertools.product(*(ways(p[0])[:12] for p in pieces)), 400):
            text = "".join(made)
            if len(text) > 12:
                continue
            for whole in {text, shrink(text)}:
                for start, end in self._fits(whole, not crossing and all(len(m) <= 2 for m in made), free=False):
                    if start < len(made[0]) and end > len(whole) - len(made[-1]):
                        return True
        return False

    def find(self, lines):
        """마지막 줄에 욕이 있는가. 앞의 줄들은 이어서 볼 때만 쓴다."""
        tokens = [(t, n) for n, line in enumerate(lines[-LINES:]) for t in apart(line).split() if re.search(r"\w", t)]
        if not tokens:
            return False
        last = len(lines[-LINES:]) - 1
        size = [sum(len(t) for t, n in tokens if n == k) for k in range(last + 1)]
        if self.ordered(lines) or ends_here(self.parent, lines) or self.phrase.search(" ".join(self._bare(lines[-1]))) or any(self.one(t) for t, n in tokens if n == last):
            return True
        for i, j in itertools.combinations(range(len(tokens) + 1), 2):
            if not 2 <= j - i <= WINDOW or tokens[j - 1][1] != last:
                continue
            at = [n for _, n in tokens[i:j]]
            # 줄을 넘을 때는 앞줄의 마지막 낱말과 새 줄의 첫 낱말만 붙인다. 가운데 줄은 두 글자까지다
            if at[0] != last and (at.count(at[0]) > 1 or at.count(last) > 1 or any(size[k] > 2 for k in range(at[0] + 1, last))):
                continue
            if self.spaced(tokens, i, j):
                return True
        return False

    def eased(self, lines):
        """혼잣말로 짜증 낸 약한 말을 뺀 줄들. 약한 말은 코드가 경고만 하므로 분류기가 그 말로 소리를 끄지 않게 한다.
        같은 줄이나 바로 다음 줄에 사람을 낮춰 부르는 말이 있으면 그대로 둔다."""
        return [line if self.person.search(" ".join(lines[n:n + 2])) else self.mild.sub(" ", line) for n, line in enumerate(lines)]

    @staticmethod
    def restored(line):
        """글자 사이에 끼운 것과 늘린 것을 걷어 내고 자모를 모은 줄. 팀의 목록에 한 번 더 물어볼 때 쓴다."""
        return " ".join(t if re.match(r"\d", t) else shrink(compose(re.sub(r"(?<=[가-힣ㄱ-ㅣ])(?:[^가-힣ㄱ-ㅣ]|[ㅋㅎㅠㅜ])+(?=[가-힣ㄱ-ㅣ])", "", t))) for t in line.split())


def ends_here(pattern, lines):
    """마지막 줄에 이 꼴이 있는가. 앞줄에서 시작해 마지막 줄에서 끝난 것도 건다."""
    front = "".join(f"{line} " for line in lines[:-1])
    return any(m.end() > len(front) for m in pattern.finditer(front + lines[-1]))


def load(path):
    return Curses(json.loads(Path(path).read_text(encoding="utf-8")))


# 말끝 뒤의 빈칸이나 문장 부호에서 나눈다. "보다 싼"의 "다"처럼 말끝이 아닌 것은 뺀다
STOP = re.compile(r"(?<=[요다죠까])[.?!…~]*\s+|(?<=[가-힣])[.?!…]+\s*(?=\S)")
NOT_END = re.compile(r"(?:^|\s)(?:다|필요|주요|중요|보다|마다|부다|[가-힣]*(?:보다|마다|까지)|그러니까|니까|[가-힣]*니까|[가-힣]*으?ㄹ까|바다|소다|사이다)$")


def sentences(line):
    """한 줄을 문장으로. 두 글자 이하의 조각은 앞 문장에 붙인다."""
    out, at = [], 0
    for m in STOP.finditer(line):
        piece = line[at:m.start()].strip()
        if NOT_END.search(piece) or len(re.sub(r"\W", "", piece)) < 3:
            continue
        out.append(line[at:m.end()].strip())
        at = m.end()
    rest = line[at:].strip()
    if rest:
        if out and len(re.sub(r"\W", "", rest)) < 3:
            out[-1] += " " + rest
        else:
            out.append(rest)
    return out or [line]


def views(line):
    """분류기에 넣을 글들: 줄 전체, 문장마다, 이어진 두 문장."""
    parts = sentences(line)
    return list(dict.fromkeys([line, *parts, *(f"{a} {b}" for a, b in zip(parts, parts[1:]))]))


# 말끝에 붙여 쓴 첫소리("좋아요ㅋㅋ"). 띄어 쓴 것과 같게 본다
STUCK = re.compile(r"(?<=[요다죠네까])(?=(?:[ㄱ-ㅎ]{2,}|[ㅋㅎ])(?:\W|$))")
# 첫소리만 적은 줄임말과 웃음
INITIALS = re.compile(r"[ㄱ-ㅎ]+(?:[ㅠㅜㅡ]{2,}[ㅋㅎ]*)?|[ㅋㅎㅠㅜㅡ]+")

# 줄임말에 붙여 쓴 말끝("ㄱㅅ요", "ㅊㅋ합니다"). 이것만 남으면 분류기에 물을 것이 없다
TAIL = re.compile(r"(?:이|하|했|드)?(?:[요용욤염여임함해한용드림]|합니다|입니다|습니다|립니다|려요|릴게요|할게요|해요|해용|했어요|었어요|하세요|하셔요|하십니다|하네요|하죠|하고|하는|에요|예요|네요|네|이다|다|야|죠|쥬|지|고)*")


def apart(line):
    return STUCK.sub(" ", line)


def bared(token):
    """낱말에서 줄임말(이어진 첫소리)을 뺀 나머지. 말끝만 남으면 빈 글이다."""
    rest = re.sub(r"^\W*[ㄱ-ㅎ]{2,}(?=[가-힣])|(?<=[가-힣])[ㄱ-ㅎ]{2,}\W*$", "", token)
    return "" if rest != token and TAIL.fullmatch(re.sub(r"\W", "", rest)) else rest


def worded(line):
    """줄임말을 뺀 줄. 첫소리만 적은 것이 욕인지는 말끝이 붙었어도 목록만으로 정하고 분류기에는 보내지 않는다."""
    return " ".join(filter(None, (bared(t) for t in apart(line).split() if not INITIALS.fullmatch(re.sub(r"[\W\d_]", "", t)))))


def ended(text):
    """글의 끝에서 문장이 끝났는가. 문장 부호와 말끝으로 본다."""
    return bool(re.search(r"[.?!…]\W*$", text) or re.search(r"[요다죠까]\W*$", text) and not NOT_END.search(re.sub(r"\W+$", "", text)))


def asks(lines, chat=False):
    """분류기에 물을 글들: [마지막 줄에서 끝난 문장들, 거기까지 아직 끝나지 않은 문장]. 앞줄에서 넘어온 문장은 붙여서 묻는다.
    채팅은 줄마다 쓴 사람이 달라서 마지막 줄만 보고, 그 줄에서 끝난 것으로 본다.
    글자가 하나뿐인 글은 묻지 않는다."""
    lines = [worded(line) for line in (lines[-1:] if chat else lines)]
    ask = lambda texts: views(" ".join(texts)) if len(re.findall(r"\w", "".join(texts))) > 1 else []
    if chat or not lines[-1]:
        return [ask(lines[-1:]), []]
    front = " ".join(filter(None, lines[:-1]))
    size = lambda text: len("".join(text.split()))
    at, parts = 0, []
    for part in sentences(f"{front} {lines[-1]}".strip()):
        at += size(part)
        if at > size(front):
            parts.append(part)
    return [ask(parts), []] if ended(parts[-1]) else [ask(parts[:-1]), ask(parts[-1:])]


CURSE, MARKED = "욕설·비방", "지정어"
# 지정어. 한 줄에 하나씩 더하고 뺀다. True이면 소리가 비슷하게 적힌 꼴도 건다(like). 다른 말과 겹치지 않는 긴 말에만 쓴다
MARKS = {
    "케찰코아툴르스": True,
    "나쁜말": False,
}
# 지정어 뒤에 붙어도 그 지정어인 말. word_mute/rules.mjs의 ENDS에 줄인 토씨 등을 더했다. "나쁜말투", "나쁜말씀"은 다른 말이다
JOSA = r"(?=(?![가-힣])|이|가|은|는|을|를|도|만|의|에|엔|로|론|와|과|랑|야|요|들|같|뿐|대로|처럼|까지|까진|부터|부턴|조차|마저|마다|밖에|보다|보단|치고|하|했|해|할|한|임|입|인)"


def pattern(word, sound):
    """지정어를 찾는 정규식. 글자 사이를 띄어 써도 찾는다."""
    letters = [f"[{''.join(c for c in map(chr, range(0xAC00, 0xD7A4)) if like(c, w))}]" for w in word] if sound else word
    return r"\s*".join(letters) + ("" if sound else JOSA)


MARK = re.compile("|".join(pattern(*mark) for mark in MARKS.items()))


def listed(match, curses):
    """코드로 거는 일 전부. 걸린 까닭들(kinds)과 소리를 끌 말인가(loud)를 돌려준다. match(앞줄, 글)는 팀의 목록이고, 원래 글과 되돌린 글을 모두 물어본다."""
    def look(lines):
        before, text = [*lines[-2:-1], ""][0], lines[-1]
        again = curses.restored(before), curses.restored(text)
        cursed = match(before, text)[0] or again != (before, text) and match(*again)[0] or curses.find(lines)
        kinds = [CURSE] * bool(cursed) + [MARKED] * ends_here(MARK, lines)
        return {"kinds": kinds or [CURSE] * bool(curses.mild.search(text)), "loud": bool(kinds)}
    return look
