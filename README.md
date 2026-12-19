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
