# Issue tracker: GitHub

작업 명세와 이슈는 이 저장소의 GitHub Issues에 둔다. 모든 작업에 `gh` CLI를 쓴다.

- 만들기: `gh issue create --title "..." --body-file <파일>`. 작업 명세는 [양식](../../.github/ISSUE_TEMPLATE/task-spec.md)을 따른다.
- 읽기: `gh issue view <번호> --json number,title,body,labels,comments`
- 목록: `gh issue list --state open --json number,title,labels`
- 댓글: `gh issue comment <번호> --body-file <파일>`
- 닫기: `gh issue close <번호> --comment "..."`

스킬이 "이슈 트래커에 게시"라고 하면 GitHub Issue를 만든다. "관련 티켓을 가져오라"고 하면 위의 읽기 명령을 쓴다.

## 이 프로젝트의 규칙

- Issue 번호가 작업 ID다. 명세 버전은 본문 첫 줄에 적고, 범위나 완료 기준을 바꾸면 버전을 올리고 댓글에 변경 요지와 사용자 승인을 남긴다.
- `ready-for-agent` 같은 라벨이나 Issue 게시 승인은 실행 승인이 아니다. 사용자가 C에서 대상 마더·명세 버전·실행 범위를 보고 전송·실행을 승인하면 C가 승인 근거를 Issue 댓글에 기록하고 직접 전달한다. 사용자가 마더에 직접 실행을 지시하는 방식도 가능하다. [전달 절차](../operations/harness.md#승인된-작업-전달)를 따른다.
- Issue 게시와 수정은 사용자가 초안을 승인한 뒤에 한다.

**PRs as a request surface: no.**
