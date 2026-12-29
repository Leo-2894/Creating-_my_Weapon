# AI가 직접 파는 라이브 방송 (LC-95~LC-98)

진행자가 캐릭터 그림과 상품을 넣고 대본을 승인하면, AI 진행자가 말하고 채팅에 답하고 구매에 감사하며 방송한다. 접속한 모두가 같은 말을 함께 듣는다. 구매는 모의이고 실제 결제는 없다.

## 켜고 끄기

처음 한 번 Python 3.12로 준비한다. 목소리 모델(Supertonic 3, 383MB)은 저장소에 없고 `models/ai-live/supertonic3`에 받는다. 모델이 없으면 브라우저 음성으로 읽는다. AI는 이 컴퓨터에 로그인된 Ollama(127.0.0.1:11434)로 부른다.

```powershell
python -m venv .venv
```

```powershell
.venv\Scripts\pip install -r ailive\requirements.txt
```

```powershell
.venv\Scripts\python -c "from huggingface_hub import snapshot_download; snapshot_download('Supertone/supertonic-3', revision='3cadd1ee6394adea1bd021217a0e650ede09a323', local_dir='models/ai-live/supertonic3', allow_patterns=['onnx/*','voice_styles/*'])"
```

3D 상품을 쓰려면 Node.js로 공개 패키지(three.js, gltf-transform, meshoptimizer)를 받는다. 받지 않으면 사진으로만 방송한다.

```powershell
npm ci --prefix ailive\web --ignore-scripts
```

저장소 맨 위 폴더에서 켠다. 준비 화면이 브라우저에 열린다. 끌 때는 그 창에서 Ctrl+C를 누른다.

```powershell
.venv\Scripts\python -m ailive
```

- 시청 화면은 `http://127.0.0.1:8780/`, 준비 화면은 `http://127.0.0.1:8780/host`이다. 준비 화면은 진행자 열쇠가 있어야 열리고, 켤 때 열리는 주소에 열쇠가 들어 있다.
- `--fake`는 가짜 AI로 켠다(요금 없음). `--port`는 포트, `--lan`은 같은 공유기의 다른 기기에서도 시청하게 한다.

## 방송하기

1. 준비 화면에서 진행자 카드와 그림, 상품(이름, 가격, 수량, 정보, 사진 1~5장, 3D 파일 하나)을 넣는다. 그림과 3D는 브라우저에서 줄여 올린다.
2. "대본 만들기"를 누르고, 노란 빈칸(정보에 없는 것)과 대본을 고친 뒤 "대본 승인"을 누른다. 고치면 다시 승인해야 한다.
3. "방송 시작"을 누른다. 멈춤, 다시 시작, 끝내기는 진행자만 할 수 있다.

진행자는 하던 문장이 끝나면 수량 알림, 구매 감사, 채팅 답을 먼저 하고, 하던 이야기가 끝나면 돌려 보기 반응, 잡담, 말 걸기를 한 뒤 대본으로 돌아온다. 소리로 바꾸기 전에 코드가 수, 할인·배송 약속, 써 본 척하는 말, 욕을 확인하고, 예비 모델이 상품 정보에 없는 말인지 한 번 더 본다.

## 비용과 외부 전송

- 상품 정보, 대본, 채팅과 닉네임이 Ollama 클라우드로 전송되고 요금이 나온다. 그림과 3D는 보내지 않는다. 목소리는 이 컴퓨터에서 만든다. 단, 목소리를 만들지 못해 브라우저가 읽을 때는 브라우저에 따라 글이 브라우저 회사의 서버로 갈 수 있다.
- 금액은 모델이 돌려준 토큰 수와 `config.json`의 요금으로 센 어림이다. 1시간에 3달러 속도를 넘으면 예비 모델로 바꾸고, 방송 하나가 5달러에 닿기 전에 AI를 부르지 않고 승인한 대본으로 마친다. 요금이 바뀌면 `config.json`을 고친다.
- 메인 모델이 4초 안에 답하지 않거나 고장 나면 예비로 바꾸고 1분 뒤 다시 해 본다. 둘 다 안 되면 승인한 대본으로, 목소리가 안 되면 브라우저 음성으로 이어 간다.

## 진행자 카드 만들기

`cards/`의 파일을 복사해 고치고 서버를 다시 켠다. 성격, 말투 예문 20~30개, 목소리(F1~F5, M1~M5), 자주 묻는 것과 답하는 법, 하지 않는 말, 정해진 문장, 그림을 담는다. 정해진 문장의 `{who}`, `{item}`, `{count}`, `{n}`, `{price}` 자리는 코드가 채운다. 그림은 `art/`에 둔다. 자동 시험이 카드마다 빠진 것을 확인한다.

## 한계

- 서버 하나에 방송 하나만 한다. 서버를 다시 켜면 준비한 내용은 남고 진행 중이던 방송은 처음으로 돌아간다.
- 돌려 본 사람은 접속한 화면 수로 센다. 한 사람이 창을 여러 개 열면 여러 명이 된다.
- Draco로 압축한 GLB는 줄이지 못한다. 움직임이 든 GLB는 멈춘 모양만 쓴다.
- 말의 확인은 정해진 규칙과 모델의 판단이라 모두 걸러 내지는 못한다.

## 파일

| 파일 | 하는 일 |
|---|---|
| `config.json` | 모델 이름과 요금, 한도, 묶는 시간 |
| `cards/*.json` | 진행자 카드. 이 파일만 바꾸면 진행자가 바뀐다 |
| `show.py` | 방송 진행. 다음에 할 말을 고른다 |
| `script.py`, `persona.py`, `check.py` | 대본 만들기, 모델에 넘기는 글, 소리 내기 전 확인 |
| `brain.py`, `voice.py` | AI와 금액, 목소리 |
| `app.py`, `files.py` | 서버, 올린 파일 |
| `web/core/` | 화면을 모르는 동작(시각 맞추기, 소리, 움직임, 그림과 3D 줄이기, 3D 돌려 보기) |
| `web/*.mjs` | 화면 |

올린 그림, 준비 내용, 쓴 금액은 `private/ailive/`에만 두고 저장소에 올리지 않는다. 채팅과 닉네임은 메모리에만 두고 방송이 끝나면 지운다. `art/`의 그림은 이 저장소에서 직접 그린 것이다.

## 시험

가짜 AI와 가짜 목소리로, 40분 방송도 시간을 빠르게 돌려 몇 초에 끝난다.

```powershell
.venv\Scripts\python -m unittest discover -s ailive/tests -t .
```

```powershell
node --test ailive/tests/core.test.mjs
```
