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
