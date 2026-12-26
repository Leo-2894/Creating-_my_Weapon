# 손동작 시험 페이지 (LC-68)

웹캠 앞에서 손 모양을 0.7초 유지하면 가짜 상품이 넘어가고(브이) 가짜 채팅창이 접힌다(주먹). 상품을 든 손에서도 되는지와 평소 손짓에 잘못 실행되는지를 잰다. 손동작은 브라우저 안에서 알아보고, 영상은 저장하거나 보내지 않는다.

## 내려받기 (한 번만)

저장소 맨 위 폴더의 PowerShell에서 한 줄씩 실행한다. 받은 파일은 git이 무시하는 `models/` 아래에 있다.

```powershell
mkdir models/gesture/tasks-vision
curl.exe -f -o models/gesture/tasks-vision-1.5.0.tgz https://registry.npmjs.org/@mediapipe/tasks-vision/-/tasks-vision-1.5.0.tgz
curl.exe -f -o models/gesture/gesture_recognizer.task https://storage.googleapis.com/mediapipe-models/gesture_recognizer/gesture_recognizer/float16/1/gesture_recognizer.task
Get-FileHash models/gesture/*.t*
tar -xzf models/gesture/tasks-vision-1.5.0.tgz -C models/gesture/tasks-vision --strip-components=1
```

`Get-FileHash`의 값이 아래와 같아야 한다.

| 파일 | 버전 | SHA-256 | 라이선스 |
|---|---|---|---|
| `tasks-vision-1.5.0.tgz` | `@mediapipe/tasks-vision` 1.5.0 | `a7c5ae711487d0d68b30d8d725d8fd468f89b3573a80d37d22879cab57db1350` | Apache-2.0 |
| `gesture_recognizer.task` | float16/1 | `97952348cf6a6a4915c2ea1496b4b37ebabc50cbbf80571435643c455f2b0482` | Apache-2.0 |

## 켜기

저장소 맨 위 폴더에서 실행하고, Chrome이나 Edge로 <http://127.0.0.1:8790/gesture/>를 연다. 끝나면 Ctrl+C로 끈다.

```powershell
python -m http.server 8790 --bind 127.0.0.1
```

## 시험하기 (약 10분)

1. "카메라 켜기"를 누르고 카메라를 허용한다. 마이크는 쓰지 않는다.
2. 손에 들 상품 하나를 준비하고 "시험 시작"을 누른다.
3. 화면 위의 안내대로 한다. 빈손 20번, 상품을 든 손 20번(브이와 주먹을 번갈아 10번씩), 평소처럼 설명 5분이다. 구간이 바뀔 때마다 "준비됐어요"를 누른다.
4. 결과 표가 나오면 "결과를 글로 복사"를 누른다.

시험하는 동안 이 창을 가리거나 다른 탭으로 옮기지 않는다. 가려진 동안은 손을 보지 못하고, 설명한 시간으로도 세지 않는다.

## 판단 규칙

값은 [rules.mjs](rules.mjs)의 `CONFIG` 한 곳에 있고 화면과 결과 표에 나온다. 사용자 시험을 시작한 뒤에는 바꾸지 않는다. 바꾸면 처음부터 다시 잰다.

- 같은 명령 모양이 점수 0.6 이상으로 0.7초 동안 한 프레임도 끊기지 않아야 실행한다. 끊기면 처음부터 센다.
- 실행한 뒤에는 명령 모양이 0.5초 동안 계속 안 보여야 손을 푼 것이다. 점수가 낮아도 명령 모양이 보이면 아직 들고 있는 것으로 본다.
- 두 손이 서로 다른 명령이면 실행하지 않는다.

시험 순서와 세는 법은 [exam.mjs](exam.mjs)에 있다.

## 외부 연결

`tasks-vision` 라이브러리는 영상이 아닌 사용 지표(성능, 쓴 기능)를 구글(`odml.pa.googleapis.com`)로 보내려 하고, 끄는 옵션이 없다. [index.html](index.html)의 보안 정책(CSP)이 자기 주소 밖으로 나가는 연결을 모두 막는다. 그래서 개발자 도구에 막혔다는 기록이 한 번 남을 수 있다.

## 테스트

```powershell
node --test gesture/gesture.test.mjs
```

판단 규칙과 세는 법만 시험한다. 모델이 실제 손을 맞게 알아보는지는 사용자 시험으로 확인한다.
