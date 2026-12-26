"""답의 금액과 수량을 근거와 견준다(LC-52). 값과 단위가 같아도 뜻(정가와 판매가, 한 개와 묶음, 배송비, 덤)이나 상품이 다르면 같은 수로 보지 않는다.

뜻은 수의 앞뒤 말에서 찾는다. 알 수 없으면 맞다고 하지 않고 답을 버리는 쪽을 고른다. 버린 답 대신 근거를 그대로 보여 준다.
"""
import re
from typing import NamedTuple

from app.product_check import CHECK, CLAUSE
from .numbers import PACK, PIECE, equal, money, read, unread

OWN = "이 상품"
NO_NUMBER, OTHER_MEANING, OTHER_ITEM, ASKED_NUMBER = "근거에 없는 수가 들어 있음", "근거와 뜻이 다른 수일 수 있음", "다른 상품의 말일 수 있음", "질문에 든 수가 근거에 없음"
NO_BUNDLE = "물은 개수의 값이 근거에 없음"
LIST, SALE, OFF, SHIP, OVER, ELSEWHERE, LATER, EXTRA = "정가", "판매가", "할인액", "배송비", "기준 금액", "다른 곳의 값", "다른 때의 값", "추가 금액"
# 금액 앞의 말. 가장 가까운 것을 쓴다
MONEY_BEFORE = [(LIST, "정가|정상가|원래|평소|원가|소비자가|기존|출시가"), (OVER, r"무료\s?배송|기준|최소\s?주문"), (SHIP, "배송비|배송료|택배비"), (OFF, "쿠폰|적립금?|포인트"),
                (ELSEWHERE, "인터넷|백화점|홈쇼핑|마트|타사|면세점|시중|매장|다른 ?데|다른 ?곳"), (LATER, r"어제|지난|저번|예전|작년|내일부터|내일은|다음\s?(?:주|달|번|방송)|방송\s?(?:이\s?)?(?:끝|후|뒤)|끝나"),
                (SALE, "오늘|지금|방송|할인|특가|판매가|세일|행사")]
# 금액 바로 뒤의 말. 앞의 말보다 먼저 본다
MONEY_AFTER = [(OVER, "(?:이상|[을은]?넘|어치|부터|을?채우)"), (OFF, "(?:이나|정도|만큼|이|을|를|씩|더|도)*(?:할인|깎|빼|저렴|싸|쌉|쌀|적립|덜|세일|이득|절약|아끼|아낄|쿠폰|차이)"), (EXTRA, "(?:이|을|를|만)?추가"),
               (LIST, "(?:에(?:팔던|팔았|판매하던|판매했|팔리던)|이?었|이?였|이?던|이?정가|이?원래)")]
GIFT, RETURN, LEAVE, ARRIVE, SHIPPING, KEEP = "덤", "교환", "출발", "도착", "배송", "보관"
TOPICS = [(GIFT, "샘플|증정|사은품|파우치|여행용|미니|리필|덤으로"), (RETURN, "교환|반품|환불"), (LEAVE, "출발|발송|나갑|나가요"), (ARRIVE, "도착|받아 ?보|받으실"), (SHIPPING, "배송|택배"),
          (KEEP, "기한|개봉|뜯|보관|상온|냉장")]
EACH = re.compile(rf"(?:{'|'.join((*PACK, *PIECE, '하나', 'ml', 'g'))})\s?당(?![가-힣])")
INNER = ("봉지", "봉", "포", "캡슐", "정", "알", "매", "장", "스틱", "개입", "입", "구")  # 한 박스 안에 든 것을 세는 단위
PACKS = "|".join(PACK[1:])  # '개'는 뺀다: '쇼핑백 한 개 더'
MORE = re.compile(rf"\d\s?\+\s?\d|[원투]\s?플러스\s?원|[사시하]면,?\s?(?:하나|(?:한|두|\d)\s?(?:개|{PACKS}))\s?더"
                  rf"|(?:(?:(?:하나|가격|{'|'.join((*PACK, *PIECE))})에|같은\s?거)\s?(?:하나|한\s?개)|(?<!샘플 )(?<!은품 )(?<!증정품 )(?<!우치 )(?:한|두|\d)\s?(?:{PACKS}))\s?더\s?(?:드(?!시)|해|얹|챙|주(?!문)|줘|증|보내)")
# MORE는 이 상품이 하나 더 오는 말이다: '1+1', '하나 사시면 하나 더', '한 박스 더 드려요'. '사은품 하나 더', '한 번 더 주문', '플러스 친구'는 아니다
GOODS = ("원", "ml", "g", *PACK, *PIECE)  # 어느 상품의 것인지 따지는 단위
COMMON = (SHIP, OVER, SHIPPING, LEAVE, ARRIVE, RETURN)  # 상품 하나의 것이 아닌 수. 앞에서 말한 상품을 잇지 않는다


# '쌀 과자'처럼 이 상품의 말 앞에 다른 이름이 붙으면 다른 상품이다. 앞말이 아래로 끝나거나 아래의 말이면 이름이 아니다
NOT_NAME = re.compile(r".*[은는이가을를의에도만로과와랑고서요면께죠지게한운인된진할던]|그|저|저희|우리|자|네|또|오늘|지금|먼저|다음|이제|다시|그럼|일단|바로|정말|진짜|여기|같이|함께|건|거|것|걸|게|분|신상|신제품|본품|인기|추천|국산|대용량|판매|방송|시험용|[가-힣]?(?:" + "|".join(PACK) + ")")
# 상품 목록에 없는 것의 이름: '비타민은요.', '식혜는 팔천 원'. 아래의 말은 상품이 아니다
SUBJECT = re.compile(r"(?<![가-힣A-Za-z0-9])([가-힣A-Za-z]{2,}?)(?:은|는)(?:요)?(?=[\s.,?!]|$)")
NOT_SUBJECT = re.compile(r".*(?:에|께|게|서|시|하|되|있|없|으|까지|부터|보|오|주|려|리|라|다|지|기|들|이|사|쓰|드)|.*(?:가격|값|금액|가|비|료|법|양|량|때|날|번|개|통|병|박스|상자|세트|묶음|포|봉지|캡슐|분|명)"
                         r"|오늘|지금|이거|이것|이건|그건|저건|우리|여러분|제품|상품|크기|무게|구성|내용물|성분|배송|택배|교환|환불|기한|보관|사용|하루|아침|저녁|점심|고객|회원|방송|행사|혜택|할인|이번|다음|내일|어제|주문|결제|구매|재고|샘플|파우치"
                         r"|사은품|증정품|방법|제형|색상|색깔|뚜껑|용기|포장|전체|전부|모두|하나|둘|셋|본품|원래|평소|요즘|처음|기본|정도|쿠폰|적립금|포인트|인터넷|백화점|홈쇼핑|마트|매장")


# 상품의 전체 이름을 불러도 다른 상품인 말: '타사 보습 크림', '어린이 보습 크림'
OTHER_KIND = re.compile(r"(?:타사|다른|딴|경쟁|시중|일반|보통|예전|기존|구형|옛날|어린이|유아|아기|아이|베이비|키즈|남성|여성|남자|여자|미니|\S+맛|임산부|강아지|고양이|반려)\S*\s?(?:\S+\s)?$")

FRONT = re.compile(r"([^\s.,?!~…\"'“”‘’()\[\]]+)([\s\"'“”‘’()\[\]]*)$")  # 이름 바로 앞의 말
POINTING = re.compile("(?:이|그|저|이번|저희|우리|오늘|지금|방금|제품은|상품은)[은는의]?")  # 이 말만 붙었으면 다른 종류라고 알리지 않는다(LC-66). NOT_NAME은 '도라지', '매운'도 꾸미는 말로 봐서 쓰지 않는다

# 질문이 무엇의 값을 묻는지 찾는 데 쓰는 말들. 아래에 걸리지 않고 남은 말을 상품의 이름으로 본다
VALUE = re.compile(r"얼[마만].*|가격.*|값.*|금액.*|비용.*|단가.*|몇.*|용량.*|정가.*|정상가.*|판매가.*|할인.*|세일.*|특가.*|무게.*|크기.*|개수.*|총량.*")
TAILS = re.compile(r"(이요|은요|는요|도요|만요|은|는|이|가|도|만|을|를|의)$")
WITH = re.compile(r"(.{2,}?)(?:이랑|랑|하고|와|과|이나|나)$")
AT = re.compile(r".+(?:에서|에게|한테|께서|으로|(?<!난)로|에|까지|부터|보다|처럼|마다|대로)(?:는|은|도|만)?")
USING = re.compile(r"먹|드[시셔실세]|마[시셔]|바[르를]|발라|[쓰써쓸]|뿌[리려]|넣|타[요서면]|섭취|복용|사용")  # 얼마나 쓰는지 묻는 말. 앞의 말은 사람이나 때일 때가 많다
CUT = re.compile(r"(?!담요|요요|.*(?:이|은|는|도|만)요$).+요|.*(?:[죠까데]|니다|네|래|냐|(?<!소시)지만|니까|[어아여해와워라]서|[았었했]고|(?:싸|좋|많|크|예쁘|괜찮|있|없|한|된|[았었였했쳤])다)")  # 여기서 말이 끊긴다
GOING_ON = re.compile(r".*(?:데|서|니까|지만|고)")  # 끊기지만 이어지는 말: '수건은 할인해서 얼마예요?'
SELLING = re.compile(r"(?:있|팔|파[시나는]|나오|나와|보여(?!요)|줘|주[시나]|살|사[고려]).*")  # '텀블러도 팔아요? 얼마예요?'
THINGS = frozenset("꿀 김 떡 빗 빵 잼 술 컵 솔 쌀 죽 껌 귤 콩 묵 옷 칼 붓 펜 책 엿 잣 깨 솥 끈 쑥 국 밥 회 배 차 초 공 약 젓".split())  # 한 글자 이름. 나머지 한 글자는 '헉', '쌤' 같은 말로 본다
DOING = re.compile(r".*(?<!라)(?<!냉)(?<!쫄)(?<!장)(?<!빔)(?<!소)(?<!당)(?<!생)(?<!건)(?<!중)(?<!밀)(?<!음)(?<!탕)(?<!컵)(?<!스타)면"  # '사면', '담으면'. '라면'은 이름이다
                   r"|.*(?:[는은한인던운건]데요?|(?:어|아|해|써|사|면|려|워|와|쳐)서|니까|(?:하|되|있|없|같|좋|많|겠|았|었|였|싸|주|보|오|가|받|먹)지만|거나|다가|도록|려고|는지|을지)"
                   r"|.*(?:나요|까요|어요|아요|해요|돼요|예요|에요|세요|네요|습니다|죠|줘요|봐요)"
                   r"|.*(?:하|되|있|없|같|많|좋|작|높|낮|쓰|파|사|받|먹|넣|담|남|주|오|보|마시|드시|하시|계시|사시|쓰시|으시|르|들)(?:는|은|던|고)|.*(?:이렇|그렇|저렇|어떻|싸|크|작|적|많|늦|빠르|쉽|좋|하|되)게|.{2,}[히]"
                   r"|큰|싼|비싼|판|산|쓴|준|온|한|된|할|살|볼|쓸|낼|드릴|.+(?:한|된|던|려준|여준|해준|보신|하신|주신|파신)")
KIND = re.compile(r".+(?:당|용|량|율|률|별|님|생|성분|피부)|.{2,}상|.*[건지복중민감]성|.+(?:엔|에선)|.+(?:몰|세일|색|쪽)|.*번째|풀세트|.*(?:특가|파격가|시세)|호가|견적|.+[달분]"
                  r"|(?:현금|카드|도매|소매|공급|시중|인터넷|온라인|매장|회원|직원|앱|기준|체험|런칭|시작|권장|적용|혜택|구매|결제)가|.*(?:나온|적힌|써진|쓰인|찍힌|붙은|올라온|계신|적인)|.+할|.*(?:하|받)기|.*[아어해사여봐]도|.+야|.*(?:라고|을까|살까|될까|이라)|.+[해봐]")  # '박스당', '휴대용', '적정량', '초등학생', '건성'
BESIDE = re.compile(r"(?:거|것|건|게|걸|선물)(?:로|용|은|는|이|가|도|만)?|[전후]에?는?|구매.*|친구.*|녀석.*|아이.*|할인(?!가).*|사이즈.*|구성.*|옵션.*|행사.*|이벤트.*|특집.*|특가.*|기획.*|시세.*|단위.*|금액.*|세일.*")  # 앞에 붙은 말은 꾸미는 말이다: '빨간 거', '생일 선물로', '추석 전에'
SUFFIX = re.compile(r"(?<=[가-힣A-Za-z]{2})(?:선물세트|세트|묶음|가격|값|한정판|단품|본품|리필|대용량)$")
PLAIN = frozenset("""
이 그 저 요 이거 그거 저거 요거 이것 그것 저것 이건 그건 저건 요건 이게 그게 저게 여기 거기 저기 거 것 건 게 걸 뭐 뭘 무엇 무슨 어디 언제 어느 어떤 어떻게 왜 누구 얘 쟤 걔
그럼 그러면 그래서 근데 그런데 그리고 그래도 혹시 진짜 정말 대체 도대체 대략 대충 보통 원래 총 총합 합산 청구 전부 모두 다 합쳐 합계 각각 각 따로 같이 함께 아직 벌써 다시 또 더 덜 좀 조금 많이 제일 가장 최대 최소 최저 최고 딱 약 거의 바로 먼저 빨리 계속 꼭 막 참 아 어 음 네 예 자 저기요 안녕 안녕하세요 와 우와 헐 대박 어머 오 잠깐 잠시 결론 소리 자막 채팅 말 말씀 일일 자기 운동 환자 따라 데 데서 타 딴 당뇨 체중
제발 아니 아니면 암튼 아무튼 어쨌든 실례지만 죄송 첫 다른 부담금 예산 한국 외국
상단 하단 제목 댓글 공지 테이블 인기 베스트 메인 대표 본 해당 위 아래 옆 중간 단독 더블 트리플 이월 정상 깜짝 마감 타임 오픈 순수 고정 반만 A B C a b c
저도 나도 연말 연초 기념 물량 공동구매 공구 총금액 변동 대비 스페셜 봄맞이 단골 파격 특집 켤레 막판 현지 라방 명품관 면세 달 해 주 반반 섞 중복 가성비 네고 에누리 흥정 딜 핫딜 목소리 수 알림 조건 앱 몽땅 보니 살래 할래 사고 재구매 정기 체험팩 입금 송금 계좌 요새 올해 작년 내년 녀석 친구들 섬
기본 기존 신규 정식 공식 권장 추천 준비 대량 소량 단체 개별 일반 특별 전용 최신 전체 최소한 예상 실제 실 순 차액 총액 잔액 영수증 상품권 기프티콘 VIP vip 등급
대신 말고 빼고 포함 제외 혼자 둘이 셋이 못 잘 한번 한꺼번에 이제 방금 곧 자주 가끔 일찍 서로 치 분 달분 달치 개월분 개월치 회분 선착순 역시 일단 결국 직접 추가 별도 이상 이하 정도 만큼 셈 점 데다 줄 채 탓 덕분 때문 경우 쪽
오늘 지금 내일 어제 모레 이번 다음 지난 지난번 이번주 다음주 아까 방금 현재 당일 평소 처음 나중 마지막 요즘 매일 하루 아침 점심 저녁 밤 낮 오전 오후 주말 평일 명절 때 동안 전 후 뒤 앞 안 밖 중 시간 날짜 기간
나 저희 제 내 제가 우리 여러분 사람 어른 성인 아이 아기 애기 애 애들 아이들 어린이 청소년 임산부 임신부 산모 엄마 아빠 어머니 아버지 어머님 아버님 부모님 할머니 할아버지 남편 아내 와이프 신랑 아들 딸 자녀 가족 친구 학생 노인 어르신 남자 여자 남성 여성 언니 오빠 누나 형 동생 이모 고객 고객님 회원 손님 직원 사장님 선생님 호스트 호스트님 쇼호스트 진행자 시청자 본인 강아지 고양이
얼굴 몸 피부 머리 두피 모발 머리카락 눈 눈가 손 발 목 입 입술 볼 이마 속 위 장 팔 다리 전신
제품 상품 물건 물품 본품 정품 신상 신상품 신제품 기획 기획전 단품 낱개 개당 하나 둘 셋 넷 여러 단일 리필 미니 대용량 소용량 대형 소형 사이즈 옵션 종류 타입 버전 모델 색 색상 색깔 향 맛 모양 디자인 재질 소재 영양제 건강식품 건강기능식품 건기식 화장품 식품 간식 먹거리 음료 선물 선물용 선물세트 세트 묶음 구성 구성품 내용물 본체 금주 매주 전주 본사 초보 시작 제작 식사 교사 의사 간호사 약사 강사 통 병 팩 포 봉 봉지 박스 상자 캡슐 알 정 장 매 개 입 캔 튜브 스틱 용기 뚜껑 포장 겉포장 포장지 샘플 증정품 증정 사은품 덤 파우치 여행용
가격 가격대 값 금액 비용 요금 정가 정상가 원가 판매가 할인가 특가 행사가 방송가 세일가 소비자가 출시가 단가 할인 할인율 세일 행사 이벤트 혜택 쿠폰 적립 적립금 포인트 마일리지 카드 현금 할부 무이자 결제 결제액 결제금액 계산 구매 구입 주문 예약 재고 수량 개수 한정 한정수량 매진 품절 방송 라이브 채널 홈쇼핑 백화점 인터넷 온라인 오프라인 매장 마트 시중 회원가 멤버십 정기배송 정기구독 구독 최저가 최종 최종가 실구매가 차이 반품비 교환비 포장비 설치비 추가금 부가세 세금 관세 수수료
배송 배송비 배송료 택배 택배비 무료배송 무료 유료 배달 퀵 도서산간 제주 제주도 해외 지방 서울 출발 도착 발송 교환 반품 환불 취소 보증 보증금 기한 유통기한 소비기한 사용기한 제조일 제조일자 보관 보관법 냉장 냉동 상온 실온
성분 함량 원료 원산지 용량 중량 무게 크기 두께 길이 높이 너비 부피 양 총량 내용량 권장량 섭취량 사용량 복용량 용법 사용 사용법 복용 복용법 섭취 섭취법 먹는법 바르는법 방법 효과 효능 기능 기능성 인증 특허 부작용 주의 주의점 주의사항 칼로리 열량 영양 영양성분 물 제형 질감 농도 두께감 단계 순서 횟수 번 회 원 돈 문의 질문 정보 설명 안내 링크 장바구니 화면 사진 영상 후기 리뷰 평점 이름 브랜드 회사 업체 제조사 국산 수입 수입산 국내산 새것 중고 나머지 전체 절반 반 외 등 중에 별
""".split())


class Line(NamedTuple):
    """근거 한 줄. key: 상품 정보는 'P1', 방송은 줄 번호. before: 바로 앞줄의 글(한 문장이 두 줄로 나뉠 수 있다). item: 앞에서 마지막으로 말한 상품. kind: 그 상품을 '초코 보리 과자'처럼 부른 줄의 (번호, 글)."""

    key: object
    text: str
    before: str = ""
    item: str = ""
    kind: tuple = ()


class Items:
    """상품을 부르는 말 찾기. own: 지금 파는 상품의 말, others: 시험용 상품 전체의 말. 엔진의 상품 종류 단어도 함께 쓴다."""

    def __init__(self, own=(), others=(), unit="", asked=()):
        """own의 첫 말은 상품의 전체 이름이다. unit: 이 상품을 파는 단위('박스'). asked: 질문이 말한, 목록에 없는 상품."""
        self.args, self.unit, self.asked = (own, others, unit), unit, tuple(asked)
        squeeze = lambda w: "".join(w.split())
        self.words = {squeeze(w): w for w in (*CHECK["items"], *others, *own, *asked)}
        self.own, self.full = {squeeze(w) for w in own}, squeeze(own[0]) if own else ""
        one = lambda w: rf"(?<![가-힣]){w}(?=(?:[은는이가을를도만의랑과]|이?[에예]요|이랑|하고)?(?![가-힣]))" if len(w) == 1 else r"\s?".join(map(re.escape, w.split()))  # '김', '꿀'은 다른 낱말 속에서 찾지 않는다
        self.find = re.compile("|".join(one(w) for w in sorted(self.words.values(), key=len, reverse=True)))

    def all(self, text):
        return [name for _, _, name in self.spans(text)]

    def spans(self, text):
        return [(m.start(), m.end(), self._name("".join(m[0].split()), text[:m.start()])) for m in self.find.finditer(text)]

    def _name(self, word, front):
        if word not in self.own:
            return self.words[word]
        name = re.search(r"([가-힣A-Za-z]+) ?$", front)
        if not name:
            return OWN
        if word == self.full and (front[-1] == " " or name[1] in ("고", "신", "새")):  # 전체 이름을 불렀으면 앞에 어떤 말이 붙어도 이 상품이다
            return name[1] + word if OTHER_KIND.search(front) or len(name[1]) == 1 and name[1] != "새" and name[1] not in PLAIN and not NOT_NAME.fullmatch(name[1]) else OWN
        if NOT_NAME.fullmatch(name[1]) or name[1] + word in self.own:
            return OWN
        return name[1] + word

    def other_kind(self, text):
        """이 상품으로 봤지만 전체 이름 앞에 다른 말이 붙어 다른 종류일 수 있는 이름들: ['초코 보리 과자']."""
        out = []
        for start, end, name in self.spans(text):
            m = FRONT.search(text[:start])
            if name == OWN and "".join(text[start:end].split()) == self.full and m and not POINTING.fullmatch(m[1]):
                out.append(m[1] + " " * bool(m[2]) + text[start:end])
        return list(dict.fromkeys(out))

    def renamed(self, text):
        """다른 상품이나 이 상품의 전체 이름을 말했는가. '과자'처럼 짧은 이름은 앞에서 말한 것을 가리킬 수 있어 뺀다."""
        return any(x != OWN for x in self.all(text)) or bool(self.full) and self.full in "".join(text.split())

    def topics(self, question):
        """질문이 값을 묻는 상품: '수건은 얼마예요?' → ['수건']. 이 상품이나 목록에 있는 상품이면 그 이름. 상품을 말하지 않았으면 []."""
        text = list(question)
        for n in read(question):
            end = re.compile("[가-힣]*").match(question, n.end).end()  # '한 박스에'의 '에'도 뺀다
            text[n.start:end] = " " * (end - n.start)
        known, words = self.spans(question), [(m.start(), m.end(), m[0]) for m in re.finditer("[가-힣A-Za-z]+", "".join(text))]
        value = next((i for i in reversed(range(len(words))) if VALUE.fullmatch(words[i][2])), None)
        using = value is not None and USING.search(question) and not re.search("얼마(?!나)|가격|값|금액", question)
        found, beside, open_, same = [], [], True, True  # open_: 값을 묻는 말과 이어져 있는가, same: 한 문장인가
        for i in [*reversed(range(len(words) if value is None else value)), *range(len(words) if value is None else value, len(words))]:
            start, end, word = words[i]
            after, last = value is not None and i >= value, i == len(words) - 1
            follow = words[i + 1][2] if not last else ""
            stop = not after and not last and re.search("[.?!~]", question[end:words[i + 1][0]])
            if stop or not after and not (last and value is None) and CUT.fullmatch(word):
                open_, same = False, same and not stop and bool(GOING_ON.fullmatch(word))
            item = next((name for a, b, name in known if a < end and start < b), "")
            noun, tail = _noun(word)
            topic = tail[:1] in tuple("은는") or tail == "도"
            named = tail in ("은", "는") and noun[-1:] != "들" and follow.startswith("얼마") and question[end:words[i + 1][0]].isspace()  # '맥주는 얼마'의 '주는'은 동사가 아니다
            if not item and (using or not noun or _plain(noun, noun if named else word) or CUT.fullmatch(word) and (not last or value is not None or re.search("[아어여해돼싸커려와워봐줘써켜나까죠지네]요$", word)) or not topic and BESIDE.fullmatch(follow)):
                if open_ and not after and word not in PLAIN and AT.fullmatch(word) and not _plain(AT_TAIL.sub("", word), ""):  # '아이 간식으로 얼마예요?'
                    open_ = False
            elif WITH.fullmatch(word):
                beside += [item or WITH.fullmatch(word)[1]] if open_ and (item or not _plain(WITH.fullmatch(word)[1], "")) else []
            elif topic and same or not after and not stop and SELLING.fullmatch(follow) or not after and not found and open_ and (value is not None or tail or last):
                found.append(item or noun)
        if found and re.search("중에", question):  # '크림이랑 치약 중에 치약은 얼마예요?'
            beside = []
        if beside and (not found or OWN in beside):
            found += beside if found else [*beside, OWN]
        return list(dict.fromkeys(found))

    def asking(self, question, before=""):
        """질문이 목록에 없는 상품을 말했으면 그 이름도 찾는 Items. before: '그건 얼마예요?'일 때 앞선 질문."""
        base = Items(*self.args)
        names = base.topics(question) or (base.topics(before) if re.search("그건|그거|그것|그게|그걸", question) else [])
        new = [x for x in names if x != OWN and "".join(x.split()) not in base.words and not base.all(x)]
        return Items(*self.args, asked=new) if new else base


AT_TAIL = re.compile("(?:에서|에게|한테|께서|으로|로|에|까지|부터|보다|처럼|마다|대로)(?:는|은|도|만)?$")


def _noun(word):
    """(이름으로 볼 말, 붙은 조사). '포도', '오이'처럼 떼면 한 글자만 남는 것은 떼지 않는다('은', '는'은 뗀다)."""
    m = TAILS.search(word)
    noun, tail = (word[:m.start()], m[1]) if m and (m.start() > 1 or m[1][0] in "은는" and m.start() or len(m[1]) == 2 and m.start()) else (word, "")
    if not tail and word != "담요" and re.fullmatch("[가-힣A-Za-z]+요", word) and not DOING.fullmatch(word):
        noun = word[:-1]
    return SUFFIX.sub("", noun), tail


def _plain(noun, word):
    """상품의 이름이 아닌 말인가."""
    return noun in PLAIN or word in PLAIN or len(noun) == 1 and noun not in THINGS or bool(VALUE.fullmatch(noun) or DOING.fullmatch(word) or DOING.fullmatch(noun) or KIND.fullmatch(noun) or AT.fullmatch(word) or TAILS.fullmatch(word))


def subject(text):
    """상품 목록에 없는 것을 말하고 있으면 그 이름. 없으면 ''."""
    names = [x for x in SUBJECT.findall(text) if not NOT_SUBJECT.fullmatch(x)]
    return f"?{names[-1]}" if names else ""


class Seen(NamedTuple):
    """글 속의 수 하나와 그 뜻."""

    num: object
    kind: str  # 금액의 뜻이나 다른 수의 주제. 모르면 ''
    packs: frozenset  # 함께 말한 개수('두 개에 45,000원'). 말하지 않았으면 비어 있다
    outer: frozenset  # packs 가운데 사고파는 단위
    inside: frozenset  # packs 가운데 한 박스 안에 든 양('1박스, 30포'의 30). 한 개의 값이다. {1}은 1+1, 한 세트, 한 포처럼 한 개의 값인지 모르는 것
    each: bool  # '개당'
    item: str


def _last(pairs, text):
    hits = [(m.start(), m.end(), name) for name, p in pairs for m in re.finditer(p, text)]
    return max(hits)[2] if hits else ""


def _bundle(text, unit=""):
    """(함께 말한 개수, 그 가운데 사고파는 단위, 그 가운데 한 개 안에 든 양). unit: 이 상품을 파는 단위."""
    nums = [n for n in read(text) if n.unit in (*PACK, *PIECE) and n.same == n.same]
    if not nums and re.search("세트|묶음|묶어", text):
        return frozenset({"세트"}), frozenset({"세트"}), frozenset()
    inner = [n for n in nums if n.unit in INNER and n.unit != unit]
    whole = [n for n in nums if n not in inner]
    if not whole:
        inside = {1} & {n.same for n in inner}
    elif {n.same for n in whole} == {1} and whole[-1].unit in PACK and (whole[-1].unit == unit or not re.search("세트|묶음|묶어", text)):
        inside = {n.same for n in inner}
    else:
        inside = {1}
    return frozenset(n.same for n in nums), frozenset(n.same for n in nums if n.unit in PACK), frozenset(inside)


def _next_item(text, items):
    """바로 뒤에 온 상품. 상품이 아닌 말은 건너뛴다. 목록에 없으면 '?이름'."""
    known = items.spans(text)
    for m in re.finditer("[가-힣A-Za-z]+", text):
        item = next((name for a, b, name in known if a < m.end() and m.start() < b), "")
        noun, _ = _noun(m[0])
        if item or not _plain(noun, m[0]):
            return [item or f"?{noun}"]
        if noun not in ("이", "그", "저", "저희", "우리", "제품", "상품"):
            return []
    return []


def seen(text, items, before="", item=""):
    """글에 나온 수와 그 뜻. before: 앞줄, item: 앞에서 마지막으로 말한 상품."""
    nums, out = read(text), []
    for n in nums:
        won = money(n)
        near = [x for x in nums if x is not n and (money(x) or not won)]
        left = max((x.end for x in near if x.end <= n.start), default=None)
        right = min((x.start for x in near if x.start >= n.end), default=len(text))
        own = items.all(text[left or 0:n.start])
        here, tail = text[left or 0:n.start], CLAUSE.split(text[n.end:right])[0]
        head = here
        if left is None and before:
            head = before[max((x.end for x in read(before) if money(x) or not won), default=0):] + " " + here
        packs = outer = inside = frozenset()
        if won:
            kind = next((k for k, p in MONEY_AFTER if re.match(p, "".join(tail.split()))), "") or _last(MONEY_BEFORE, head)
            if m := re.match(r"인\s?(정상가|정가|원가|출시가|배송비|택배비|배송료|쿠폰|적립금?|포인트)", tail):  # '삼만 원인 정가'
                kind = _last(MONEY_BEFORE, m[1])
            packs, outer, inside = _bundle(head, items.unit)
            if not packs:
                packs, outer, inside = _bundle(tail, items.unit)
            if MORE.search(head + text[n.start:n.end] + tail):
                inside = frozenset({1})
        else:
            kind = _last(TOPICS, here) or _last(TOPICS, tail) or _last(TOPICS, head)
            if kind == SHIPPING:  # '배송: 2일 안에 출발'은 도착이 아니다
                kind = _last(TOPICS, tail) if _last(TOPICS, tail) in (LEAVE, ARRIVE) else kind
        carried = ""
        if won and re.match(r"인\s", tail):  # '이만 구천 원인 세럼', '만 구천 원인 비타민': 뒤에 온 것의 값이다
            own = _next_item(tail[1:], items) or own
        if n.unit in ("", *GOODS) and kind not in COMMON:
            near_before = left is None and not items.all(before) and subject(before)
            carried = subject(here) or (items.all(tail) or [""])[-1] or near_before or (left is None and (items.all(before) or [""])[-1]) or item
        out.append(Seen(n, kind, packs, outer, inside, bool(won and EACH.search(head)), own[-1] if own else carried))
    return out


def _kind_ok(a, b, won):
    if won:
        return (a or SALE) == (b or SALE)
    if GIFT in (a, b):
        return a == b
    return not a or not b or a == b or SHIPPING in (a, b) and {a, b} <= {SHIPPING, LEAVE, ARRIVE}


def _packs_ok(want, have, outer):
    """want: 답이나 질문이 말한 개수, have: 근거가 말한 개수. 1은 말하지 않은 것과 같다."""
    return want - {1} <= have and outer - {1} <= want


def _item_ok(have, target, text):
    if have.startswith("?"):
        return have[1:] in text
    if not have or have == OWN:
        return not target or OWN in target
    return have in target


def check(answer, question, cited, items, past=""):
    """답 한 줄의 수가 근거(cited: Line 목록)와 맞는가. 맞으면 '', 아니면 버리는 이유. past: 앞선 질문과 답('그건 얼마야?'가 가리키는 것)."""
    topics = set(items.topics(question))
    asked_items = topics or set(items.all(question) or items.asked or items.all(past)[-1:])
    evidence = [s for x in cited for s in seen(x.text, items, x.before, x.item)]
    said, hit = seen(answer, items), []
    piece = re.search("봉|낱", f"{question} {answer}") or MORE.search(question) or any(n.unit in INNER for n in read(f"{question} {answer}"))  # 한 봉지의 값을 물었을 수 있으면 든 양까지 맞아야 한다
    if unread(answer):
        return NO_NUMBER
    for s in said:
        n = s.num
        if n.unit == "일" and n.same == 1 and re.match(r"에?\s*(?:한|두|세|\d)", answer[n.end:]):  # '하루에 두 번'의 하루
            continue
        if n.same != n.same:  # 읽을 수 없는 수는 근거에 글자 그대로 있어야 한다
            if any(answer[n.start:n.end] in x.text for x in cited):
                continue
            return NO_NUMBER
        same = [e for e in evidence if equal(n, e.num)]
        if not same:
            return NO_NUMBER
        won = money(n)
        kind, packs = s.kind or _last(MONEY_BEFORE if won else TOPICS, question), s.packs or _bundle(question)[0]
        same = [e for e in same if _kind_ok(kind, e.kind, won) and (not won or _packs_ok(packs, e.packs, e.outer if piece else e.outer - e.inside) and s.each == e.each)]
        if not same:
            return OTHER_MEANING
        target = {s.item} if s.item and s.item[0] != "?" else set(items.all(answer)) or asked_items
        if n.unit in ("", *GOODS) and not any(e.kind in COMMON or _item_ok(e.item, target, f"{question} {answer} {past}") for e in same):
            return OTHER_ITEM
        hit += [e.item or OWN for e in same if n.unit in GOODS and e.kind not in COMMON]
    if hit and asked_items and not any(_item_ok(x, asked_items, question) for x in hit):  # 수건을 물었는데 "크림은 24,000원입니다"
        return OTHER_ITEM
    missing = [q for q in read(question) if not any(equal(q, e.num) for e in evidence)]
    if any(q.unit in PACK and q.same != 1 for q in missing):  # "네 박스는?"에 두 박스의 값
        return NO_BUNDLE
    if not said and any(q.unit in (*GOODS, "%") or re.match("네|예|맞|그렇", answer) for q in missing):  # "2만 원 맞죠?"에 "네, 맞습니다"
        return ASKED_NUMBER
    target = set(items.all(answer)) | asked_items or {OWN}
    talked = [set(items.all(x.text)) for x in cited if not re.search("배송|택배|교환|반품|환불", x.text)]
    if talked and all(t and not t & {*target, OWN} for t in talked):  # 수가 없어도 다른 상품의 말로 답하면 버린다
        return OTHER_ITEM
    return ""


def plain(x):
    """묶음도 정가도 아닌, 이 상품 한 개의 판매가인가."""
    return (x.kind or SALE) == SALE and not x.packs & x.outer - x.inside - {1} and not x.each


def unsure(a, b):
    """무엇의 수인지 몰라 differ가 견주지 못한 다른 값이 있는가('하루 2캡슐'과 '하루 세 캡슐'). 이때는 모델이 알린 것을 따른다."""
    counts = {*PACK, *PIECE}
    same = lambda x, y: equal(x.num, y.num) or equal(y.num, x.num) or x.num.same == y.num.same and {x.num.unit, y.num.unit} <= counts
    x, y = ([p for p in one if not any(same(p, q) for q in other)] for one, other in ((a, b), (b, a)))
    priced = [any(money(p.num) for p in one) for one in (a, b)]
    if all(priced):  # 값은 differ가 견줬다. 사고파는 개수는 값의 조건이다
        if any(money(p.num) for p in (*x, *y)):
            return False
        x, y = ([p for p in one if p.num.unit not in PACK] for one in (x, y))
    return any((p.item or OWN) == (q.item or OWN) and not (p.kind and q.kind) and not money(p.num) and not money(q.num) for p in x for q in y)


def differ(a, b):
    """단위와 뜻이 같은데 값이 다른 수가 있는가. a, b: Seen 목록."""
    sure = lambda x, y: x.num.unit in ("원", "ml", "g") or x.kind and y.kind  # 다른 수는 무엇의 수인지 둘 다 알 때만 견준다
    return any(x.num.unit == y.num.unit and x.num.same != y.num.same and sure(x, y) and (x.packs - {1} == y.packs - {1} or 1 not in x.inside | y.inside and x.packs - x.inside - {1} == y.packs - y.inside - {1}) and x.each == y.each
               and (x.item or OWN) == (y.item or OWN) == OWN and _kind_ok(x.kind, y.kind, money(x.num)) for x in a for y in b)
