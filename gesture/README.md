# 모션 등록 시험 페이지 (LC-87)

쇼호스트가 카메라 앞에서 움직이는 모션을 직접 등록해 다음 상품, 채팅 숨기기·보이기, 방송 종료에 연결하는 시험이다. 상품을 든 채 다른 손으로 한 모션을 알아보는지와 평소 설명을 잘못 알아보는지를 잰다. 상품, 채팅, 방송은 지어낸 것이다. 모션은 브라우저 안에서 알아보고, 영상은 저장하거나 보내지 않는다.

정해 둔 손 모양을 쓰던 시험은 평소 설명 중에 잘못 실행되어 이 페이지로 바꿨다. 지난 기록은 [PR 65](https://github.com/Leo-2894/Creating-_my_Weapon/pull/65)와 [PR 68](https://github.com/Leo-2894/Creating-_my_Weapon/pull/68)에 있다.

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

## 모션 등록하기

1. "카메라 켜기"를 누르고 카메라를 허용한다. 마이크는 쓰지 않는다.
2. 기능 옆의 "모션 등록"을 누른다. 숫자를 세는 동안 손을 화면 안에 들고 멈춰 있다가, "지금!"이 나오면 모션을 한 번 하고 그대로 멈춘다. 이것을 세 번 한다.
3. "검사 시작"을 누르고 30초 동안 그 모션을 하지 않고 평소처럼 설명한다. 잘못 알아본 수를 보고 "쓰기"나 "다시 등록"을 누른다. "쓰기"를 눌러야 저장된다.

평소 설명에서 하지 않는 크고 분명한 모션이 유리하다. 손이 사라졌거나, 거의 움직이지 않았거나, 세 번이 서로 다르거나, 다른 기능의 모션과 비슷하면 이유를 알려 주고 저장하지 않는다. 다시 등록하는 동안에는 전에 등록한 것이 남아 있고, "쓰기"를 누르면 바뀐다.

**모션을 하기 전과 한 뒤에는 손을 0.3초 넘게 멈춰야 한다.** 쓸 때도 같다. 방송 종료 모션은 확인 창까지만 열고, 마지막은 버튼으로 누른다.

## 시험하기 (약 15분)

1. 세 기능에 모두 모션을 등록한다.
2. 손에 들 상품 하나를 준비하고 "시험 시작"을 누른다.
3. 화면 위의 안내대로 한다. 상품을 든 채 세 모션을 번갈아 10번씩 모두 30번 하고, 등록한 모션을 하지 않고 평소처럼 5분 설명한다. 두 부분 모두 "준비됐어요"를 누르면 시작한다. 설명 5분은 멈추지 않고 다 채운다.
4. 결과 표가 나오면 "결과를 글로 복사"를 누른다. 도중에 멈추면 표에 "끝까지 하지 않음"과 실제로 잰 횟수, 설명한 시간이 나온다.

시험하는 동안 이 창을 가리거나 다른 탭으로 옮기지 않는다. 가려진 동안은 손을 보지 못하고, 설명한 시간으로도 세지 않는다. 시험 중에는 상품, 채팅, 확인 창이 바뀌지 않고 알아본 수만 센다. 그래서 "실행" 버튼도 시험이 끝나거나 그만둘 때까지 꺼진다.

## 알아보는 규칙

기준값은 [motion.mjs](motion.mjs)의 `CONFIG` 한 곳에 있다. 사용자 시험을 시작한 뒤에는 바꾸지 않는다. 바꾸면 처음부터 다시 잰다.

- 멈춤과 멈춤 사이의 움직임 **전체**를 모션 하나로 본다. 쉬지 않고 움직이는 손에는 모션이 없고, 비슷하게 시작해 다르게 끝나는 움직임은 다른 모션이다.
- 좌표를 손바닥 크기로 나누고 위치를 빼서, 화면에서의 자리와 카메라와의 거리가 달라도 같게 본다. 손가락 모양과 손의 기울기는 남긴다.
- 움직임을 같은 시간 간격의 자세 24개로 줄여 순서대로 견준다. 등록한 세 번 가운데 두 번 이상과 차이, 움직인 폭, 걸린 시간이 모두 기준 안이면 같은 모션이다.
- 손이 0.2초 넘게 안 보이면 그 모션은 끊긴 것이다. 두 손은 따로 본다.
- 실행한 뒤 1초 안에 시작한 움직임은 손을 되돌리는 것으로 보고 넘긴다.

등록 순서는 [register.mjs](register.mjs), 시험 순서와 세는 법은 [exam.mjs](exam.mjs)에 있다. 기능을 더할 때는 `motion.mjs`의 `ACTIONS`와 [page.mjs](page.mjs)의 `RUN`에 하나씩 더한다.

## 저장하는 것

이 브라우저의 `localStorage`에 `gesture-motions` 하나만 저장한다. 기능 이름, 모션의 길이(ms), 손바닥 크기로 나눈 손 관절 좌표가 들어 있다. "지우기"를 누르면 그 기능의 것이 지워진다. 시험 결과는 저장하지 않는다.

## 외부 연결

`tasks-vision` 라이브러리는 영상이 아닌 사용 지표(성능, 쓴 기능)를 구글(`odml.pa.googleapis.com`)로 보내려 하고, 끄는 옵션이 없다. [index.html](index.html)의 보안 정책(CSP)이 자기 주소 밖으로 나가는 연결을 모두 막는다. 그래서 개발자 도구에 막혔다는 기록이 한 번 남을 수 있다.

## 테스트

```powershell
node --test gesture/gesture.test.mjs
```

지어낸 손 좌표로 규칙, 등록, 저장, 세는 법을 시험한다. 실제 손을 잘 알아보는지는 사용자 시험으로만 확인한다.
