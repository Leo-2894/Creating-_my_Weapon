# 음성 파일 욕설 확인 시험 사이트 (LC-76)

음성 파일을 넣으면 실제 방송과 같은 속도로 Amazon Transcribe에 보내 받아 적고, 걸린 말이 나오면 경고 로그에 적는다. 이 PC에서만 열린다(127.0.0.1).

- **방송 끝남**(빨강): 말하면 방송을 끝내는 짧은 목록에 걸렸다. 시험에서는 끝까지 듣는다.
- **경고만**(노랑): 채팅에서 막는 목록에만 걸렸다. 실제 방송은 끝나지 않는다.
- 끝까지 확인했을 때만 "걸린 말 없음"이라고 한다. 끊김, 멈추기, 받아 적은 말이 없는 파일은 따로 알린다. 받아쓰기가 잘못 적거나 빠뜨린 말은 알 수 없다.

## 켜기

[README의 가상환경](../README.md#실행), JDK 21(`JAVA_HOME`), AWS CLI 로그인이 필요하다. 팀 저장소는 backend를 한 번 빌드해 둔 것이어야 한다(`gradlew bootJar`). 저장소 맨 위 폴더에서 실행한다.

```powershell
python -m audio_check.server --team <팀 저장소 폴더> --sha <커밋> --aws-profile <프로필 이름>
```

<http://127.0.0.1:8797/>을 Chrome이나 Edge로 연다. 끝나면 Ctrl+C로 끈다.

## 견주는 코드

팀 저장소의 `--sha` 커밋에서 받아쓰기와 줄 나누기(`ai-engine/app/transcribe.py`), 견주기(`ProfanityFilter`, `SpeechProfanity`), 욕설 목록 둘을 켤 때마다 읽어 그대로 돌린다. 우리 저장소에는 복사하지 않는다. 바로 앞줄을 잇는 규칙(`SpeechService`)만 [team.py](team.py)의 `Checker`에 옮겼다.

## 비용과 저장

- 보낸 시간은 `--usage` 파일(기본 `private/audio-check.json`, git에서 제외)에 더하고, 다시 켜도 이어서 센다. `--limit`(기본 20분)을 넘을 파일은 시작하지 않는다. AWS는 연결 하나에 적어도 15초의 요금을 받아서 짧은 파일도 15초로 센다.
- 보내기 직전에 음성을 AWS의 서비스 개선에 쓰지 않는 설정(`optOut`)을 확인하고, 아니면 보내지 않는다. 저절로 다시 보내지 않는다.
- 소리, 받아 적은 글, 걸린 말은 파일과 로그에 적지 않는다.

## 테스트

받아쓰기는 가짜라서 돈이 들지 않는다. 팀 코드와 견주는 시험은 `TEAM_REPO`와 `TEAM_SHA`를 줄 때만 돌고, CI에서는 건너뛴다.

```powershell
$env:TEAM_REPO = "<팀 저장소 폴더>"; $env:TEAM_SHA = "<커밋>"; python -m unittest tests.test_audio_check
node --test tests/audio_check.test.mjs
```
