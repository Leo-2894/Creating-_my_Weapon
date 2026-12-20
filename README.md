# 가상 방송 발언 AI 규제 판정 지연 측정 (LC-01~LC-05)

합성 화장품 라이브 방송 대본을 한 줄씩 AI 판정기에 넣고, 위반 **검토 후보**를 콘솔에 띄우고, 발언별 지연·호출 상태·토큰을 CSV로 남긴다. 결과는 검토 후보이며 법적 위반 판정이 아니다. 범위는 [제품 명세](docs/product/spec.md) 버전 1이다.

## 실행

Python 3.10 이상, 표준 라이브러리만 쓴다.

```bash
python -m lc.runner --mode mock                    # 모의: 외부 호출 없음
python -m lc.runner --mode real --max-calls 20     # 실제: Ollama Cloud 호출
python -m unittest discover -s tests               # 자동 테스트(모델 호출부를 가짜 객체로 대체)
```

옵션: `--interval`(발언 간격, 초, 기본 1), `--max-calls`(실행당 호출 상한, 기본 20), `--timeout`(호출 시간 초과, 초, 기본 60), `--model`, `--out`(CSV 경로, 기본 `results/run-<mode>-<시각>.csv`). 요약은 콘솔과 `<CSV>.summary.json`에 남는다.

## 모의·실제 모드

- 모의(`mock`): 기준 목록의 `mock_keywords` 포함 여부로 판정한다. CSV `mode` 열과 로그에 `모의`로 표시된다. 부정·인용 문장도 걸리는 단순 모의다.
- 실제(`real`): 로컬 Ollama 서버(`http://localhost:11434`)를 거쳐 `gpt-oss:120b-cloud`를 부른다. 실행 전에 Ollama 실행과 로그인이 필요하다. 추론 수준은 `think: low`로 고정했다.

## 과금·외부 전송

실제 모드에서는 발언 텍스트와 기준 목록이 Ollama Cloud(ollama.com)로 전송되고 사용량이 과금될 수 있다. 실행 전에 모델명과 호출 상한이 출력된다. 재시도하지 않으며, 상한에 이르면 남은 발언은 `상한 초과 미호출`로 기록한다. 이 도구는 키를 읽거나 저장하지 않는다(Ollama 로그인 상태를 쓴다).

## 파일

- `lc/data/script.json`: 합성 대본(LC-01). 상품 4개, 발언 18건, 사람 작성 정답(전문 검토 필요).
- `lc/data/criteria.json`: 규제 기준 7개와 출처(LC-02). 요지와 참조 위치만 적었다.
- `lc/model_client.py`: 모델 호출부(교체 지점). `lc/judge.py`: 프롬프트·응답 검증. `lc/runner.py`: 실행기 CLI.
- `results/real-*.csv`: 실제 호출 기록. 기본 출력 `results/run-*`는 git에서 제외된다.

## 제한

- 지연은 로컬 PC에서 Ollama Cloud까지 왕복을 포함한 값이며 네트워크·서버 상태에 따라 달라진다. p95는 nearest-rank 방식이라 표본 18건에서는 최댓값이다.
- 정답과 기준 목록은 지침 원문(첨부 PDF, 시행규칙 별표 5) 대조 없이 작성했다. 전문 검토가 필요하다.
- 무효 응답(깨진 JSON, 필수 필드 누락, 목록에 없는 기준 ID)은 `판정 무효`로 기록하고 위반 로그를 띄우지 않는다.

# 방송 녹음 STT·문맥 파악 속도·비용 측정 (LC-06~LC-09)

저장소 밖에 둔 실제 방송 녹음의 측정 구간(기본 앞 10분)을 실제 시간 속도로 로컬 Whisper에 흘려 넣어 발화별 말 끝 → 확정 자막 지연을 재고, 10초마다 최근 60초 자막으로 방송 상태(현재 상품, 진행 요약, 최근 언급된 가격·용량·구성)를 받아 갱신 지연·토큰을 잰다. 범위는 [제품 명세](docs/product/spec.md) 버전 2다. 정확도는 재지 않는다.

## 설치 (Windows, NVIDIA GPU)

확인한 환경: Windows 11, Python 3.14.7, RTX 5070 Laptop(8GB), NVIDIA 드라이버 621.24.

```bash
python -m venv .venv
.venv/Scripts/python -m pip install faster-whisper nvidia-cublas-cu12 "nvidia-cudnn-cu12>=9,<10" "av<17"
```

- `av<17`: faster-whisper 1.2.1은 PyAV 19의 `av.open()`과 맞지 않는다(`unexpected keyword argument 'metadata_errors'`). 16.x로 고정한다.
- CUDA 라이브러리는 pip 패키지(`nvidia-cublas-cu12`, `nvidia-cudnn-cu12`)로 받는다. 측정기가 실행 때 그 DLL 폴더를 찾아 등록한다. CUDA Toolkit을 따로 설치하지 않는다.
- Whisper 모델(`large-v3-turbo`, 약 1.6GB)은 첫 실제 실행 때 Hugging Face에서 사용자 캐시(`~/.cache/huggingface`)로 내려받는다. 저장소에 들어오지 않는다.
- 모의 모드와 자동 테스트는 표준 라이브러리만 쓰므로 가상환경 없이 기본 Python으로도 돈다.

## 실행

```bash
python -m lc.bench --mode mock                                  # 모의: STT·모델 모두 모의, 60초 합성 흐름, 기다림 없음
.venv/Scripts/python -m lc.bench --mode real --audio <mp3 경로>  # 실제: 앞 10분, 실제 시간 속도(약 10분 걸림)
python -m unittest discover -s tests
```

주요 인자: `--start`·`--duration`(측정 구간, 초), `--stt-model`(기본 `large-v3-turbo`), `--max-buffer`(무음으로 닫히지 않아도 강제로 받아쓰기할 버퍼, 기본 30초), `--device`(기본 `cuda`, 실패하면 `cpu`·`--cpu-model`(기본 `small`)로 대체하고 결과에 표시), `--period`(기본 10초), `--window`(기본 60초), `--max-calls`(문맥 파악 호출 상한, 기본 60), `--timeout`, `--price-in`·`--price-out`(100만 토큰당 단가, 없으면 금액 `확인 불가`), `--out`(기본 `results`), `--private-dir`(기본 `~/.lc-private`).

## 출력과 원문 보관

- `results/stt-<실행>.csv`: 발화별 말 시작·끝, 확정 시각, 지연, 상태(확정/누락), 글자 수. 무음 구간에서 나온 자막은 `지어낸 문장 의심` 행.
- `results/context-<실행>.csv`: 주기별 창, 자막 수·글자 수, 갱신 지연, 호출 상태, 판정(유효/무효/호출 실패/미호출), 토큰.
- `results/summary-<실행>.json`: STT(장치·모델·대체 여부, 발화 수, 확정·누락·지어낸 문장 의심 수, 지연 p50/p95, 실시간 대비 처리 속도, 최대 GPU 메모리)와 문맥 파악(호출 수, 갱신 지연 p50/p95, 토큰, 1시간당 호출·토큰 추정, 금액).
- 자막·방송 상태 원문은 `--private-dir/<실행>/subtitles.jsonl`, `states.jsonl`에만 쓴다(저장소 밖). CSV·요약에는 원문이 없다. `results/stt-*`·`context-*`·`summary-*`, 음성 파일(`*.mp3` 등), `.venv/`, `private/`, `models/`는 git에서 제외된다.

## 측정 방식

1. 측정 구간 전체에 Silero VAD(faster-whisper 내장, 무음 0.5초 기준)를 먼저 돌려 발화와 말 끝 시각(녹음 기준)을 기록한다.
2. 같은 음성을 0.5초씩 실제 시간 속도로 흘려 넣는다. 발화가 0.5초 무음으로 닫히면 그 구간을 받아쓰기해 확정 자막으로 낸다(버퍼가 `--max-buffer`초, 기본 30초에 이르면 강제로 받아쓰기. 말이 끊기지 않는 방송에서는 이 값이 지연 상한을 정한다). 받아쓰기가 밀리면 밀린 만큼 지연에 들어간다.
3. 발화별 지연 = 그 발화와 겹친 확정 자막이 나온 시각 − 말 끝 시각. 겹친 자막이 없으면 `누락`이고 지연을 무한대로 두어 p95에 포함한다(누락이 5%를 넘으면 p95는 `누락 포함 산출 불가`).
4. 문맥 파악은 별도 스레드에서 한 번에 하나만 호출한다. 앞 호출이 끝나지 않았거나 창에 자막이 없으면 호출하지 않고 그 사유를 기록한다. 갱신 지연 = 상태 출력 시각 − 창 끝 시각.
5. 실시간 대비 처리 속도 = 받아쓰기 계산 시간 합 ÷ 음성 길이. GPU 메모리는 `nvidia-smi`의 GPU 전체 사용량 최댓값이며 측정 전 값(`gpu_mem_baseline_mib`)을 함께 적는다.

## 외부 전송·과금

실제 모드에서 Ollama Cloud(ollama.com)로 나가는 것은 최근 자막 텍스트뿐이다. 음성은 나가지 않는다(STT는 로컬). 호출 전 모델명과 상한을 출력하고, 재시도하지 않는다. Ollama Cloud의 과금 방식은 확인하지 않았으므로 토큰 수로 기록한다.

## 제한

- 측정은 녹음 파일을 실시간처럼 흘려 넣은 것이다. 실제 마이크·송출 입력의 버퍼링·네트워크 지연은 들어 있지 않다.
- 말 끝 시각은 VAD 추정값이다. 무음 판정 대기(0.5초)가 지연에 포함된다.
- 모의 모드의 지연·처리 속도는 흉내 낸 값이다. 실제 측정은 실제 모드 결과만 쓴다.

# STT 확정 방식·자막 정확도 비교 (LC-10~LC-12)

같은 녹음 구간을 강제 받아쓰기 버퍼·무음 기준 조합마다 실제 시간 속도로 다시 돌려, 문장 단위 지연과 자막 정확도를 한 표로 비교한다. 문맥 파악은 호출하지 않는다(Ollama 0회). 범위는 [제품 명세](docs/product/spec.md) 버전 3이다. 설치는 위 측정기와 같다.

## 실행 순서

```bash
python -m lc.compare --mode mock                                                    # 모의: 조합 8개, 기다림 없음
.venv/Scripts/python -m lc.compare --mode real --audio <mp3> --draft --ref-start 120  # 1. 정답 자막 초안(약 30초)
.venv/Scripts/python -m lc.compare --mode real --audio <mp3>                          # 2. 조합 비교(약 80분, 정확도 확인 불가)
.venv/Scripts/python -m lc.compare --mode real --audio <mp3> --ref <작업 폴더>/reference.txt --words <작업 폴더>/words.txt --hint  # 3. 정확도·힌트 비교(약 10분)
```

- 실행 시간: 조합마다 측정 구간 길이만큼 걸린다(실제 시간 속도라 줄일 수 없다). 기본 조합 8개(버퍼 2·3·5·10초 × 무음 0.3·0.5초) × 10분 ≈ 80분, 힌트 비교 1회 ≈ 10분. 긴 실행은 백그라운드로 돌린다.
- 조합별 자막은 작업 폴더(`--work-dir`, 기본 `~/.lc-private/compare/<mode>`, 저장소 밖)에 저장된다. 같은 명령을 다시 돌리면 끝난 조합은 다시 실행하지 않는다. 그래서 3단계는 정확도만 다시 계산하고 힌트 조합 하나만 새로 돈다. 다른 녹음·구간·모델로 바꾸면 작업 폴더를 바꾸거나 비운다(다르면 실행을 멈춘다).
- 인자: `--buffers 2,3,5,10`, `--silences 0.3,0.5`, `--start`·`--duration`, `--ref-start`·`--ref-len`(정답 자막 구간, 측정 구간 기준 초, 기본 120초부터 120초), `--ref`, `--words`, `--hint`.

## 정답 자막과 단어 목록

1. `--draft`가 측정 구간을 오프라인으로 받아써(단어 시각 포함) `sentences.jsonl`(문장 기준 시각)과 `reference.txt`(정답 자막 초안)를 작업 폴더에 만든다. 초안은 `--ref-start`부터 `--ref-len`초 안에 가운데가 드는 문장들이고, 실제 구간(문장 경계)을 콘솔과 `reference.window.json`에 적는다.
2. 녹음을 들으며 `reference.txt`의 틀린 글자를 고쳐 저장한다. 줄바꿈·띄어쓰기·문장부호는 채점에서 무시한다.
3. 단어 목록은 UTF-8 텍스트, 한 줄에 한 단어다(상품명·브랜드·성분·효능 표현). 띄어 쓴 단어와 붙여 쓴 단어는 같게 센다.

## 지표

- 문장 단위 지연: 오프라인 받아쓰기의 문장 끝 시각(마지막 단어 끝) → 그 문장과 겹친 확정 자막이 나온 시각. 겹친 자막이 없으면 누락(지연 무한대, p95에 포함). 발화 단위(VAD) 지연·누락과 지어낸 문장 의심 수도 함께 적는다.
- CER: 정답 자막 구간 안에 가운데가 드는 확정 자막을 이어 붙여 정답과 글자 단위 편집 거리 ÷ 정답 글자 수(글자·숫자만 비교).
- 단어 인식률: 단어마다 min(정답 등장 수, 자막 등장 수)의 합 ÷ 정답 등장 수의 합.
- 가장 나은 설정: 문장 단위 p95가 가장 낮은 조합(같으면 p50, 그다음 CER). 단어 힌트(`hotwords`)는 이 설정에서 켜고 끈 결과를 비교한다.
- 결과: `results/compare-<실행>.csv`, `results/compare-summary-<실행>.json`(git 제외). 수치만 있고 원문은 없다.

## 제한

- 정답 자막 구간 경계에서 확정 자막과 정답 문장이 어긋나 CER에 몇 글자가 더해질 수 있다. 조합끼리는 같은 조건이다.
- 문장 기준 시각은 오프라인 받아쓰기의 단어 시각 추정값이다.
