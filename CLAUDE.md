# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

B2B IT 블로그(Tistory) 자동화 시스템. Google Sheets(`keyword_calendar_v2`)가 두 파이프라인 사이의 DB/상태 저장소 역할.
- **Pipeline A** (`n8n/`, Docker): 키워드 → SERP → LLM 콘텐츠 생성 → 교차 검증 → 시트에 `발행대기`로 기록
- **Pipeline B** (`src/`, Python + SeleniumBase): 시트에서 `발행대기` 글을 읽어 카카오 로그인 → Tistory 발행 → URL/상태 기록. SEO 운영 작업(색인, CWV, 사이트맵, 썸네일)도 담당
- 상세 설계: `masterplan_v2.3.md` / 개발 이력: `process.md` / 운영 가이드: `docs/EXECUTION_GUIDE.md`, `docs/SHEETS_GUIDE.md`

## Common Commands

```bash
pip install -e ".[dev]"

# Tests
make test-unit                  # tests/unit/ (외부 서비스 불필요)
make test-integ                 # Google Sheets 자격증명 + 브라우저 필요
make test-e2e                   # 전체 발행 흐름
python -m pytest tests/unit/domain/test_post_entity.py -v
python -m pytest tests/unit/domain/test_post_entity.py::TestPostEntity::test_mark_publishing -v

# Quality
make lint                       # ruff check src/ tests/
make typecheck                  # mypy src/ --ignore-missing-imports
make coverage                   # domain+application ≥ 80% (--cov-fail-under)
make validate-ddd               # grep 기반 계층 import 위반 검사
make quality                    # test-unit + coverage + lint + typecheck + validate-ddd + test-n8n
ruff check --fix src/ tests/

# n8n (Pipeline A)
docker compose up -d            # localhost:5678
```

### CLI (`src/interface/cli.py`) — 플래그 하나당 모드 하나

```bash
python -m src.interface.cli                      # 기본: 고스트 복구 → 카테고리 자동분류 → 발행 → CWV 점검
python -m src.interface.cli --revise             # 수정대기 → 기존 Tistory 글 업데이트
python -m src.interface.cli --recover-failed [--force-reset]
python -m src.interface.cli --check-index        # 미색인 사유 기록, 콘텐츠 문제만 수정대기
python -m src.interface.cli --generate-sitemap
python -m src.interface.cli --status             # 블로그 현황 출력
python -m src.interface.cli --discover-keywords [--auto-register] [--discover-days N]
python -m src.interface.cli --generate-term-keywords [--auto-register]  # 볼트 용어 → 키워드
python -m src.interface.cli --sync-categories [--auto-update]
python -m src.interface.cli --set-thumbnails [--thumbnail-max N]
python -m src.interface.cli --publish-pages      # AdSense 필수 페이지
```

운영 환경에서는 launchd(`~/Library/LaunchAgents/com.blog-automation.*.plist`)가 모드별로 실행함(00:00 discover-keywords, 08:30 recover-failed, 09:00 발행, 10:00 revise, 14:00 check-index, 15:00 dashboard, 일요일 23:00 sync-brain-terms). crontab은 쓰지 않음(중복 실행 방지). plist는 `~/bin/run_pipeline_b.sh`·`~/bin/run_dashboard.sh`를 호출하는데, 이 둘은 저장소의 같은 이름 스크립트를 가리키는 심볼릭 링크이므로 **저장소 스크립트를 고치면 곧바로 운영에 반영됨**. launchd는 셸 초기화를 하지 않으므로 스크립트는 `PROJECT_DIR`/`PYTHON`에 절대경로 기본값을 쓰고, `BLOG_PROJECT_DIR`/`BLOG_PYTHON`으로 덮어쓸 수 있음. 인터프리터는 저장소의 전용 venv(`.venv/bin/python`, pyenv 3.11.11 기반)로, 공용 pyenv와 패키지 버전이 충돌해 분리함(seleniumbase 4.56↔다른 프로젝트 google-genai의 websockets, 2026-10-29). 파이썬을 직접 지정하는 plist 4개(dashboard-hub·naver-dashboard·naver-session-check·telegram-bot)도 같은 경로를 씀. 패키지는 `.venv/bin/python -m pip install …`로 설치하고, mypy는 1.x(`python_version 3.9` 검사 유지)·click은 mypy 3.9 파싱이 되는 8.3.x로 고정. **실행 중인 작업이 있을 때 `run_*.sh`를 제자리에서 고치지 말 것** — bash는 스크립트를 읽어 가며 실행하므로 길이가 바뀌면 엉뚱한 위치부터 이어 실행함. `run_pipeline_b.sh`는 `.pipeline_b.lock` 디렉토리 락으로 동시 실행을 막고, 끝나면 남은 Chrome 프로세스를 정리함. 로그는 `logs/`.

**헬스 체크**: `scripts/health_check.py`(읽기 전용)가 launchd 종료 코드·당일 발행·락·n8n 컨테이너와 01:00 실행을 점검해 이상이 있으면 텔레그램으로 1건 알린다. `--dry-run`으로 메시지만 확인. launchd `com.blog-automation.health-check`가 매일 09:30에 `--daily-summary`로 실행한다(2026-11-25 설치, 롤백은 `docs/HEALTH_CHECK.md`).

**백업**: `scripts/backup.py`(읽기 전용)가 n8n 워크플로·자격증명(+암호화 키 `config`)과 Sheets 전 탭 CSV를 `backups/`(gitignore, 0600)에 저장하고 각각 7개만 남긴다. `--dry-run` 지원, 복구 절차·검증 기록은 `docs/BACKUP.md`. launchd `com.blog-automation.backup`이 매일 03:30에 실행한다(2026-11-25 설치, 롤백은 `docs/BACKUP.md`). tar.gz에 키가 함께 들어 있으므로 암호화 없이 외부로 내보내지 말 것.

**잠자기 대응**: `scripts/wake/`의 root LaunchDaemon이 매일 00:55·08:55 깨우기를 다시 예약한다(`pmset schedule`은 일회성이라 필요). root는 `/Library/Application Support/blog-automation/`의 root 소유 사본만 실행하고 저장소 파일은 실행하지 않는다. 설치·제거는 사용자가 `sudo bash scripts/wake/install.sh`·`uninstall.sh`로 직접 한다(에이전트는 sudo 실행 금지). 충전기 상시 연결이 전제다. 상세는 `docs/WAKE_SCHEDULER.md`.

### 관리자 대시보드 (`src/interface/web/`) — 수동 발행

자동 발행과 별개로, 로그인한 관리자가 게시물 현황을 보고 `발행대기` 글을 1건씩 수동 발행하는 로컬 웹앱 (Flask, 두 번째 Composition Root).

```bash
python -m src.interface.web hash-password   # .env: DASHBOARD_ADMIN_PASSWORD_HASH='...'
python -m src.interface.web gen-secret      # .env: DASHBOARD_SECRET_KEY=...
python -m src.interface.web reset-password  # 비밀번호 초기화: .env 해시·시크릿 교체(기존 로그인 끊김) + hub 재시작
python -m src.interface.web hub            # 통합 대시보드 /naver/·/tistory/ (운영은 launchd가 8787에서 실행)
DASHBOARD_PORT=8788 make dashboard         # 단독 실행(탭 없음) — hub가 8787을 잡고 있으면 다른 포트 필요
python -m pytest tests/unit/interface -v    # 인증·CSRF·라우트·작업 실행기 테스트
```

- 수동 발행은 `PublishSelectedPostUseCase`: 자동 발행과 같은 규칙(본문 3000자·품질 70점·일일 쿼터·중복 키워드·내부 링크)을 적용하되, 거부 시 게시물 상태를 바꾸지 않음. 발행 불가 사유는 `publish_blockers()`로 목록/상세 화면에도 표시
- 티스토리와 네이버(#42)는 `Haiku검증`의 JSON 불리언 `passed: false`를 새 글 자동·수동 발행에서 차단하고, 사유를 로그와 글 상세에 표시한다. '검수 승인'은 AM열에 기록한 본문 지문이 현재와 일치할 때 검증 실패 차단만 해제한다. 검증 기록이 없거나 읽을 수 없거나 `passed`가 불리언이 아니면 기존 품질 점수 규칙을 따른다. 수정 발행에는 기존 재검증 규칙을 적용한다.
- 티스토리 키워드 추천은 `AI브레인용어` 탭에서 뽑는다(`GenerateKeywordsFromTermsUseCase`, `top_n=15`) — 그대로 두면 용어 해설 주제로 쏠린다. 등록은 `RegisterKeywordUseCase`가 두 탭과 중복 검사하지만 동의어(예: 교섭/협상)는 못 잡는다
- 자동 파이프라인과 같은 `.browser_data`를 쓰므로 `DirectoryPipelineLock`(`run_pipeline_b.sh`와 같은 `.pipeline_b.lock`)을 잡은 뒤에만 브라우저를 엶. 자동 실행 중이면 거부
- 목록은 50행씩 최신순(아래 행 먼저) 서버 페이징(`?page=`, 상태·검색 유지, 집계 타일은 전체 기준). 시트 전체 읽기(0.8~1.2초)는 `web/cache.py` `RefreshingCache`가 30초 들고 있다가 이전 목록을 주며 뒤에서 새로 읽고(10분 넘으면 기다림), 대시보드 POST가 성공하면 바로 비운다. 상세·발행 판단은 캐시 없이 시트를 읽는다. 키워드 추천(검색광고 API·AI-Brain 용어)도 30분(빈 결과 1분) 캐시, 처음엔 0.8초만 기다리고 '불러오는 중' + meta refresh
- 발행은 `PublishJobRunner` 백그라운드 스레드에서 동시에 1건만 실행, 작업 상태는 메모리에만 있음(서버 재시작 시 사라짐). 작업 페이지는 meta refresh로 갱신(CSP상 JS 없음)
- 비밀번호 변경: 로그인 뒤 상단 '비밀번호 변경'(`/account/password`)에서 현재 비밀번호 확인 + 새 비밀번호(12자 이상, 현재와 달라야 함). 현재 비밀번호 실패는 로그인 제한에 합산. `PasswordChanger`(`password_reset.py`)가 CLI 초기화와 같은 `reset_admin_password`로 `.env` 해시·시크릿을 바꾸고, 허브 두 앱이 함께 쓰는 인증기 해시와 두 앱의 `SECRET_KEY`를 바로 갈아 끼운다 — 재시작 없이 양쪽에 반영되고 바꾼 본인 포함 모든 로그인이 끊긴다. `.env` 저장이 실패하면 아무것도 바꾸지 않는다. 비밀번호를 잊었을 때는 여전히 CLI `reset-password`
- 로그인 상태 유지(#25): 로그인 화면 체크박스를 켜면 세션을 `DASHBOARD_REMEMBER_DAYS`(기본 30, 1~365)일, 끄면 지금처럼 8시간 유지한다(둘 다 마지막 요청 기준). 기간은 쿠키 Expires와 서버 서명 시각 둘 다로 지킨다 — 앱 기간은 긴 쪽으로 두고 체크하지 않은 세션의 8시간은 `web/session_lifetime.py`가 따로 거른다. 허브 두 탭이 같은 쿠키라 한쪽에서 켜면 양쪽 모두 유지되고, 비밀번호를 바꾸면(시크릿 교체) 유지 세션도 끊긴다
- 보안: 모든 페이지 로그인 필요, 모든 POST CSRF 검증, IP별 로그인 5회/15분 제한, `127.0.0.1` 바인딩 기본(외부 바인딩은 `DASHBOARD_ALLOW_REMOTE=true` 필요 — HTTP라 HTTPS 프록시 뒤에서만)
- 통합 대시보드: launchd `com.blog-automation.dashboard-hub`(KeepAlive, 127.0.0.1:8787, `scripts/`의 plist)가 `python -m src.interface.web hub`로 상시 실행. `/naver/`·`/tistory/` 두 앱(`hub.py`, werkzeug `DispatcherMiddleware`)이 같은 시크릿·쿠키 경로 `/`로 로그인을 공유하고 로그인 제한(`LoginThrottle`)도 합산한다. 상단 탭으로 전환, `/`는 `/naver/`로. 재시작은 `launchctl kickstart -k gui/$(id -u)/com.blog-automation.dashboard-hub` — 8787을 다른 프로세스가 잡고 있으면 KeepAlive가 30초마다 실패를 반복한다. 단독 실행(`--platform`)은 탭 없이 그대로 동작한다. 되돌릴 때는 hub를 unload하고 `com.blog-automation.naver-dashboard` plist를 load
- 폰 접속은 Tailscale `tailscale serve --bg <포트>`(Funnel 금지). 바인딩은 127.0.0.1 그대로 두고 `.env`에 `DASHBOARD_EXTRA_HOSTS=<맥>.<tailnet>.ts.net`·`DASHBOARD_SECURE_COOKIES=true` — 없으면 Host 검사가 400을 낸다(2026-09-29 실측). 자동 실행 20분 전에는 발행·시험을 거부(`app.py` `AUTOMATION_TIMES`, launchd 시각과 맞출 것)

### 네이버 블로그 (`--platform naver`)

- 흐름: `naver_calendar` 탭 '대기' → n8n `workflow_naver.json` → '발행대기' → 매일 11:00 품질 게이트를 통과한 글 1건 자동 발행(#28, 사람 승인 없음). 통합 대시보드 `/naver/` 탭(단독 실행은 `--platform naver`)에서 사람이 1건씩 먼저 발행할 수도 있다. 하루 1건. n8n 워크플로(ID `SGXJWwyw6GW5aN6w`)는 **활성**이라 매일 02:00에 스케줄로 돈다. '대기' 키워드가 있으면 글을 만들고, 0건이면 시트 읽기에서 멈춰 LLM을 부르지 않는다. 대시보드 '지금 생성'(n8n CLI execute)으로 바로 1회 돌릴 수도 있다. 프롬프트를 고치면 같은 ID로 `n8n import:workflow`해야 중복이 안 생기고, import하면 비활성으로 바뀌므로 `n8n update:workflow --id=SGXJWwyw6GW5aN6w --active=true` 후 `docker compose restart n8n`까지 해야 02:00 실행이 유지된다
- 사람 입력 없음(#28, 2026-12-22 결정): 예전에는 초안이 `[[직접 해 보니]]` 문단을 남기고 대시보드 빠른 입력으로 사람이 채워야 발행됐다. 이제 프롬프트는 그 문단을 만들지 않고(1인칭 가짜 경험 금지는 유지), `publish_blockers`도 표시로 막지 않는다. 예전 초안에 남은 표시 줄은 `domain/services/experience_marker.py`의 `strip_experience_placeholder`가 발행(`naver/content.layout_blocks`)·미리보기에서 빼고, 3,000자도 그 줄을 뺀 글자로 센다. 시트 본문은 고치지 않는다
- **워크플로우 JSON은 손으로 고치지 않는다**: 노드 코드는 `n8n/code_nodes/naver/*.js`, 프롬프트는 `n8n/prompts/prompt_naver_*.md`가 원본이고 `python scripts/build_naver_workflow.py`가 `workflow_complete.json`을 복사해 넣는다. 원본을 고친 뒤 스크립트를 돌려 n8n에 다시 가져올 것. `make test-n8n`이 최신 여부를 검사한다
- 로그인: 처음은 사람이 `python scripts/naver_blog.py login`('로그인 상태 유지' 체크), 세션은 `.browser_data_naver/`. 만료되면 대시보드 '네이버 다시 로그인'이 `.env`의 `NAVER_LOGIN_ID/PW`를 자동 입력하고 폰 네이버 앱 2단계 승인을 최대 300초 기다린다(`naver/login.py`). 버튼 1회에 제출 1회 — 비밀번호 오류·캡차는 즉시 중단(반복 실패는 보호조치). 07:30 launchd `com.blog-automation.naver-session-check`가 `check --notify`로 점검해 만료일 때만 새 봇(`NAVER_TELEGRAM_BOT_TOKEN`, 채팅 `TELEGRAM_CHAT_ID`)으로 알리고, 대시보드 발행·수정 발행이 로그인 실패로 끝나도 알린다. 07:30은 `AUTOMATION_TIMES`에도 들어 있다. `NAVER_BLOG_ID`는 로그인 아이디가 아니라 블로그 주소(`sangpedia`)
- SmartEditor 실측(2026-09-23): 진입은 `?Redirect=Write`(`/postwrite`는 홈으로 튕길 때가 있음), 제목·본문 입력은 숨은 `input_buffer*` iframe으로 간다. 셀렉터는 `naver/selectors.py` 한 곳
- 본문 양식(`content.build_naver_html`): 소제목(H2) → 인용구 박스, 문단 → 한 문장 한 줄 가운데 정렬 + 문단 사이 빈 줄. 발행 시 변환하므로 n8n·프롬프트와 무관
- 사진 = 원고로 그린 카드(#43): 대표 1장 + 앞쪽 소제목 4곳, 최대 5장. 규칙은 `domain/services/content_cards.py`(원고 문구만, 목록 카드는 구간의 글을 모두 싣는다: 목록 밖 줄글은 아래쪽 안내 글로. 길거나 하위 목록·표·글꼴에 없는 기호가 있어 다 싣지 못하면 일부만 싣지 않고 이유를 남기고 비움), 자리 계획은 `naver/card_plan.py` 하나를 준비·발행기·미리보기가 함께 쓰고, 그리기는 `naver/card_renderer.py`(남색 #14213D·노랑 #FFC857, 글꼴은 저장소의 나눔고딕, SIL OFL). 외부 요청이 없고 같은 원고면 같은 파일이라 **카드는 저장하지 않는다**. 카드로 만들 내용이 없는 자리(`PhotoSlot.empty_reason`)는 비운 채 발행하고 막지 않는다. 그리기에 실패한 자리만 빠짐으로 기록해 발행을 막는다. 카드 모양을 바꾸면 `CARD_VERSION`을 올린다. Pollinations는 티스토리 썸네일(`cli.py`)만 쓴다. 예전 `uploads/naver/ai/`(워터마크 있는 사진이 섞여 있음)는 읽지 않는다. 네이버에는 입력 버퍼 iframe에 **파일 paste**로 붙인다. HTML `<img>`(URL·data URI)는 에디터가 버린다. 판정은 `pstatic.net` 사진이 생길 때까지 — 빈 '전송중' 칸을 성공으로 보고 다음 글을 붙이면 업로드가 끊긴다
- 사진 표시(`domain/services/photo_markers.py`): n8n 초안이 소제목마다 남기는 `<!-- 사진: 영어 장면 -->`은 #43부터 쓰지 않고 발행 때 지운다. 대시보드 편집의 '사진 올리기'는 회전 반영·EXIF 제거 후 `uploads/naver/`에 저장하고 FAQ 앞에 `[[사진:파일]]`을 넣는다 — 발행 때 그 자리에 붙이고 카드 5장 상한과 따로 센다. 그리지 못한 카드 자리에는 글 화면 '카드 이미지' 칸의 자리별 '이 자리에 사진 올리기'로 직접 만든 사진을 넣는다 — `PrepareAiPhotosUseCase.fill_gap`이 자리 이름(키워드+소제목)으로 `PhotoCache`(`uploads/naver/slots`, 사람이 올린 사진만)에 보관하고 빠진 자리에서 빼므로, 발행은 그 소제목 아래에 카드 대신 붙이고 본문은 바뀌지 않는다(재검증 없음). 모두 채우면 사진 게이트가 풀린다. 두 표시는 3,000자 검사(Python·n8n 구조 검사 모두)에서 빠진다. 시트 D열 `콘텐츠유형`이 `템빨`인 글(생성 프롬프트 T는 미구현, plans/temppal 10 문서 제안)은 카드를 만들지 않고 직접 올린 사진만 붙인다 — 게임 화면 오인·넥슨 IP 규칙 때문(`domain/services/photo_policy.py`의 `NO_AI_PHOTO_CONTENT_TYPES`, 미리보기도 같게). 같은 글은 대시보드 '공식 문서 캡처 넣기'도 막고(버튼 숨김 + 서버 403, `allows_doc_captures`), n8n 검증 메시지에 `콘텐츠유형: 템빨` 줄을 넣어 `prompt_naver_h_verification.md`의 '템빨 글 추가 판정 규칙'을 건다. 대시보드 등록은 D열을 비우므로 템빨 키워드는 D열을 채워 등록할 것
- 키워드 추천(대시보드 키워드 화면): `.env`에 `NAVER_AD_*`(검색광고 API)가 있으면 `SuggestVolumeKeywordsUseCase`가 `__main__.NAVER_KEYWORD_PILLARS`(AI 실무·경제) 시드로 연관 키워드를 받아 월 300~5,000회, 축 기준 단어 포함, 두 탭과 띄어쓰기 무시 중복 제외로 추린다. 연관 키워드는 엉뚱한 게 섞이고(연말정산→IRP), 광고 경쟁도(compIdx)는 거의 다 '높음'이라 안 쓴다. 연관검색어는 2026-04 종료, 자동완성 수집은 약관 위험이라 쓰지 않는다
- 발행된 글 고치기: 대시보드에서 편집·저장하면 `수정대기`, '수정 발행'이 `?Redirect=Update&logNo=` 수정 화면에서 제목 교체 → 본문 전체 삭제 → 발행 양식으로 다시 붙이기 → 기존 태그 지우고 새로 → 발행(`ReviseSelectedPostUseCase`, `adapter.update`). 주소·첫 발행일 유지, 하루 한도 미차감. 발행을 누르기 전 실패는 기존 글에 영향 없고 수정대기로 남는다(덮어쓰기라 재시도해도 중복 없음). 발행했던 글의 발행실패는 복구 시 수정대기로 간다
- 발행 확인 뒤 URL을 못 받거나 브라우저 오류가 나면 사유에 "발행 여부 수동 확인 필요"가 남는다 — 네이버에서 직접 확인 전에는 다시 발행하지 말 것(중복 발행)
- 네이버 수동 발행도 `.pipeline_b.lock`을 잡는다. 락을 나누면 안 된다: `run_pipeline_b.sh`의 Chrome 정리(`pkill -f ...browser_data`)가 `.browser_data_naver`에도 걸려 발행 중인 네이버 브라우저를 죽인다. 대신 자동 실행 시각(08:30·09:00·10:00·11:00·14:00) 전후에 네이버 발행을 하면 그 자동 실행이 `[SKIP]`으로 건너뛰어진다
- **예약 자동 발행(#16 → #28)**: 매일 11:00 launchd `com.blog-automation.naver-publish`가 `python -m src.interface.web publish-approved`(명령 이름은 설치된 plist와 맞추려고 그대로)로 `PublishReadyPostUseCase` → `PublishSelectedPostUseCase.execute(row)`를 부른다. 사람 승인은 없다(#28): 발행대기 글 중 발행 불가 사유(3,000자·품질 70점·재검증·카드 이미지 빠짐)가 없는 글을 **오래된 행부터** 1건 고른다. 카드를 아직 준비하지 않은 글(#20 '카드 이미지 준비 필요')은 그 자리에서 `PrepareAiPhotosUseCase`로 먼저 만들고, 다 되면 발행한다. 빠진 사진이 생기면 네이버 봇으로 알리고 다음 글로 넘어간다(게이트는 그대로 — 재시도 성공·직접 업로드·생략 전에는 해당 글을 발행하지 않는다). 한 번 실행에 사진 준비는 `MAX_PHOTO_PREPARES_PER_RUN`(3)건까지이고, 상한에 닿으면 만들기만 멈추고 이미 준비된 글은 계속 후보다. 일시 오류(시간 초과·연결 실패·5xx·429·무료 주소 요청 간격)로만 빠진 글은 다음 실행 때 다시 만들되 글당 `MAX_PHOTO_ATTEMPTS`(3)회까지이고(`PhotoCheck.attempts`, `photo_check_policy.retryable_check`), 처음 만드는 글을 재시도보다 먼저 만든다. 사진 실패 알림은 1통(`PrepareAiPhotosUseCase.execute(alert=False)`). 오늘 이미 발행했으면 선택 전에 조용히 끝낸다. 중복 키워드 글은 이번 실행에서 빼고, 블로그에 확실히 있는 글(발행완료·수정 중, `confirmed_keywords`)과 겹칠 때만 `.pipeline_b.lock` 안에서 다시 읽어 확인한 뒤 '보관'(보류, 사유 남김)하고 알린다 — 남겨 두면 매일 맨 앞에서 거부되며 대기열이 멈춘다. 발행중·결과 불명 글과만 겹치면 쓰지 않는다. 발행대기가 있는데 발행 가능 0건이면 막힌 사유(글당 첫 사유, 5건까지)를 1통 알린다. 예전 `[[직접 해 보니]]` 변형(붙여 쓰기·전각·NBSP, 대괄호 하나는 줄 첫머리만)도 발행 때 지운다 — 줄 첫머리 표시는 줄 전체(사람 요청), 문장 중간은 표시만. 링크 글자·코드 펜스·표의 다른 칸은 건드리지 않는다. 사진 표시가 아닌 `[[…]]` 자리표시가 보이는 글에 남으면 **네이버만** 발행을 막는다(`strict_placeholders`, `[[1]]`·`[[:digit:]]`·`[[x]](url)`·`[[ ]]`·코드는 제외. 티스토리는 검사하지 않음). 잠금·재조회·사유·한도·중복은 수동 발행과 같은 코드다. 발행하지 않을 글은 대시보드에서 '보관'(보류)한다. 상세·목록 화면은 대상 글에 '자동 발행 대상' 안내만 보인다. **`run_pipeline_b.sh`를 거치지 않는다** — 그 스크립트가 락을 먼저 잡으면 발행이 늘 거부된다. 로그인은 저장된 세션 확인만 하고 `relogin`(자동 입력·2단계 대기)은 부르지 않는다 — 만료면 중단하고 네이버 봇으로 알린다. 결과는 모두 네이버 봇으로 알린다. 잠금·한도·로그인 만료·플랫폼 일일 한도는 발행대기로 남아 다음 날 다시 시도하고, 확실한 실패·결과 불명은 발행실패로 남는다. 종료 코드는 실패만 1. 11:00은 `AUTOMATION_TIMES`·`platform.NAVER_AUTO_PUBLISH_TIME`과 맞출 것(테스트가 plist와 비교). 시트 AN열 `발행승인지문`(#16)은 더 이상 읽고 쓰지 않는다. 검증 뒤 본문을 고친 글은 여전히 '검수 승인' 또는 다시 생성이 있어야 발행된다(재검증 게이트). 사람이 직접 쓴 원고는 n8n 검증을 거치지 않아 품질 점수 0이라 자동 발행되지 않는다
- **자동 발행 중단과 재개(#30)** 네이버 자동·수동 발행 직전에 `.naver_publish_pause.json`에 보호 기록을 저장한다. 저장하지 못하면 발행하지 않고 경보를 보낸다. 자동 발행 확정 실패 시 사유로 교체하고, 교체 실패나 프로세스 강제 종료 시 보호 기록이 남는다. 수동 발행의 일반 실패는 기존 중단 상태를 복원한다. 외부 호출 전 발행중 저장 예외가 확인되면 원본 행이 발행대기이고 발행 정보가 없는지 대조한다. 확인되면 이전 상태로 돌아가며, 조회에 실패하면 시트 복구 뒤 재개 시 다시 검사한다. 강제 종료로 호출 여부가 불명확하면 대기 상태만으로 해제하지 않는다. 중단 시 당일 재실행부터 원고 선택을 중단하고 다음 날부터 중단 중인 날마다 네이버 봇으로 한 번 알린다. 알림 날짜를 먼저 기록하고 전송 실패가 명확할 때만 같은 날 재시도를 허용한다. 전송 시간 초과나 서버 오류 등 결과가 불명확하면 중복 방지를 위해 당일 재전송하지 않는다. 날짜 저장 직후 전송 전에 프로세스가 종료되면 그날 안내가 누락될 수 있다. 외부 발행 성공 후 시트 저장이 실패하면 보호를 유지한다. 시트 원본의 해당 행이 발행완료이고 발행일과 URL이 일치하며 당일 발행분이 한도 집계에 포함될 때까지 관리자 재개와 수동 신규 발행을 차단한다. 조회 실패나 보호 파일 손상 시에도 중단을 유지한다. 파일이 손상되면 먼저 정상 기록을 복구한다. 발행 중에는 재개 버튼을 숨기고, 이전 중단 화면에서 보낸 요청은 거부한다. 대시보드에서 재개하거나 수동 발행에 성공하면 해제된다. 로그인 만료, 잠금, 한도, 사진 준비 실패, 발행 결과 불명은 이 중단을 유발하지 않는다. 재개 후에도 품질과 한도를 다시 검사한다.
- 상위 글 수집은 SerpAPI 네이버 엔진(`engine=naver`, `web_results`)으로 한다. 네이버 검색 API는 발급이 막혀(2026-09-23) 쓰지 않는다. 티스토리와 같은 `SERPAPI_KEY`·월 250회 한도를 나눠 쓴다(네이버는 하루 1건 → 월 약 30회). SerpAPI는 블로그 전용 검색(`where=blog`)을 지원하지 않아 블로그·카페·웹 문서가 섞여 온다

## Architecture

DDD 4-Layer + Hexagonal. 의존 방향: `Interface → Application → Domain ← Infrastructure`

| Layer | Path | May Import | May NOT Import |
|-------|------|-----------|----------------|
| Domain | `src/domain/` | stdlib only | Application, Infrastructure, 외부 패키지 |
| Application | `src/application/` | Domain | Infrastructure |
| Infrastructure | `src/infrastructure/` | Domain (Port 구현) | Application |
| Interface | `src/interface/cli.py`, `src/interface/web/` | 전부 (Composition Root 2개) | — |

`make validate-ddd`는 `src.infrastructure`/`src.application` import 문자열만 grep함 — **Domain에서 외부 패키지를 import해도 잡지 못하므로** 직접 확인할 것.

### 구성 요소 위치

- **Ports** (`src/domain/ports/`): `PostRepository`, `BrowserPort`, SEO/Sitemap/Keyword/Notification/ImageGeneration/CategorySync/SiteProfile 포트
- **Adapters** (`src/infrastructure/`): `persistence/`(Google Sheets, InMemory, JSON site profile), `browser/`(Selenium/Tistory), `seo/`(PageSpeed CWV, GSC 색인, sitemap), `image/`(Pollinations 기본, `OPENAI_API_KEY` 있으면 DALL-E), `notification/`(Slack/Telegram/Null)
- **Test doubles**: `InMemoryPostRepository`(`persistence/in_memory_repo.py`), `MockBrowserAdapter`(`browser/mock_browser.py`)
- **Use Cases** (`src/application/use_cases/`): CLI 모드와 거의 1:1 대응. 생성자 DI로 Port만 받음
- 의존성 조립은 모두 `cli.py`의 `_revise`, `_check_index` 등 모드별 함수와 `_main_inner` 안에서 이루어짐

### Tistory 발행 (`src/infrastructure/browser/`)

`SeleniumBrowserAdapter`(BrowserPort) → `tistory_editor`(오케스트레이터)가 여러 모듈을 조합: `kakao_auth`(로그인, 세션은 `.browser_data/` 유지), `api_publisher`(발행 + 재시도), `content_injector`/`form_filler`(에디터 조작), `markdown_converter` + `html_transformer`(Markdown→HTML, lazy loading, FAQ JSON-LD), `publish_verifier`(URL/entry_id 추출), `dom_selectors`(셀렉터 fallback 체인).

### Post 상태 머신 (`src/domain/entities/post.py`)

`PostStatus` enum의 **값은 한글 문자열이고 시트 J열에 그대로 저장됨** (`대기`, `생성중`, `발행대기`, `발행중`, `발행완료`, `발행실패`, `보류`, `수정대기`, `수정중`).

```
WAITING → GENERATING → PENDING → PUBLISHING → PUBLISHED → REVISION_PENDING → REVISING → PUBLISHED
                          │          │  ↑ ghost reset                              ↑ ghost reset
                          ↓          ↓
                        HOLD       FAILED → PENDING or REVISION_PENDING (recover)
```

- 잘못된 전이 시 `InvalidStatusTransitionError` (`src/domain/exceptions.py`)
- WAITING/GENERATING은 n8n(Pipeline A)이 시트에 직접 기록함
- `is_publishable()`: PENDING + 본문 ≥ 3000자 + `quality_score ≥ 70`
- 고스트 복구(`ResetStuckPostsUseCase`): 중간에 끊긴 `발행중`은 블로그에 올라갔는지 알 수 없으므로 발행대기로 되돌리지 않고 발행실패 + "발행 여부 수동 확인 필요"로 둔다(자동 복구·`--recover-failed`·`--force-reset` 모두 제외, 관리자가 확인 후 '되돌리기'). `수정중`은 덮어쓰기라 수정대기로 되돌린다

### Google Sheets 스키마

컬럼 번호는 `src/infrastructure/persistence/column_map.py`의 `COL` dict에만 정의되어 있음(1-based, A~AN — AI는 n8n이 쓰는 URL슬러그, AJ~AM은 재시도횟수·다음재시도시각·검증본문지문·승인본문지문, AN은 네이버 탭의 발행승인지문(#16, #28부터 쓰지 않음), 추가 절차는 `docs/SHEETS_GUIDE.md`). 시트 컬럼을 바꿀 때는 이 파일과 n8n 워크플로우의 Sheets 노드를 함께 수정해야 함.

### Pipeline A (`n8n/`)

- `workflow_complete.json`이 메인 워크플로우
- `code_nodes/*.js`는 Code 노드의 원본 소스이고, 워크플로우 JSON의 `jsCode` 필드에 **인라인 복사**되어 있음(동기화 스크립트 없음). `.js`만 고치면 n8n에 반영되지 않으므로 JSON도 같이 수정하거나 n8n UI에 다시 붙여넣을 것. `make test-n8n`(`n8n/code_nodes/tests/workflow_sync.test.js`)이 둘의 일치와 jsCode 문법을 검사한다
- **n8n 보안**: URL Validation·Fetch Official Docs는 내부 주소를 요청하지 않고 리다이렉트를 단계마다 검사한다. 컨테이너에는 `.env` 전체가 아니라 워크플로가 쓰는 `$env` 키만 넣는다 — 새 `$env` 키를 쓰면 `docker-compose.yml`에도 추가. 적용·롤백은 `docs/N8N_SECURITY.md`
- **티스토리 프롬프트 원본은 `code_nodes/route_prompt_workflow.js`**(노드 `Route Prompt (A/B/C)`, PROMPT_A/B/C 인라인 + 공통 규칙 노트). 교차 검증 프롬프트 원본은 `code_nodes/build_verify_request.js`의 `SYSTEM_PROMPT`. 티스토리 프롬프트는 이 두 파일에만 있다(예전 `route_prompt.js`·`prompts/prompt_a~d*.md` 사본은 배포되지 않고 내용이 갈라져 삭제함)
- 프롬프트 분기: 시트 **D열 `콘텐츠유형`**에 비교/트렌드가 있거나 키워드에 `vs`가 있으면 B, 에러/트러블슈팅/해결이면 C, 나머지 A. `add_keyword_row`(대시보드·CLI 등록)는 D열을 비우므로 트러블슈팅 글을 원하면 D열을 따로 채워야 한다
- 티스토리 워크플로 ID는 `ty52rqOEJ6ZjNF2L`. 반영은 백업 후 같은 ID로 `n8n import:workflow` → `n8n update:workflow --id=… --active=true` → `docker compose restart n8n`(절차는 `docs/EXECUTION_GUIDE.md`). 키워드 하나만 다시 만들 때는 시트 상태를 `대기`로 두고 `docker exec blog-automation-n8n-1 n8n execute --id ty52rqOEJ6ZjNF2L`
- **키워드 발굴 조회 기간**: `DEFAULT_LOOKBACK_DAYS = 90`. 저트래픽 블로그에서 28일 창은 쿼리별 노출이 흩어져 `min_impressions=5`를 아무도 못 넘긴다(2026-09-23 실측: 28일 0건 / 90일 10건). `--discover-days`로 조절
- **로그인은 세션 재사용이 먼저다**: `SeleniumBrowserAdapter.login()`이 `.browser_data/tistory_session.json`(0600)의 쿠키를 주입해 관리 페이지 접근으로 검증하고, 실패할 때만 카카오 OAuth를 탄다. 매 실행이 OAuth를 타면 카카오 이상탐지가 2FA를 띄운다(2026-09-23 실측: 기동 7회에 2FA 3회). 세션 파일에는 티스토리 도메인 쿠키만 담는다 — 카카오 `_kau`는 유출 시 피해가 크고 tiara는 추적용이라 제외. 제출 뒤 2FA도 티스토리도 아닌 화면이면 `kakao_auth`가 그 화면의 제목·표시 문구를 로그에 남긴다
- **카카오 보안문제(캡차)는 그날 자동 로그인을 멈춘다**: 제출 뒤 화면 본문에 '아래 문제에 답해'·'자동입력 방지'·'보안문자'·'captcha'가 있으면 `kakao_auth`가 `LoginChallengeError`(`LoginFailedError` 하위)를 올린다(2026-11-24·25 실측 화면). `SeleniumBrowserAdapter.login()`이 `.browser_data/kakao_challenge_block.json`에 날짜를 남기고 텔레그램으로 **1회** 알린다(블로그·시각·수동 로그인 방법). 같은 날 다른 모드(revise·recover-failed·대시보드 수동 발행·카테고리·썸네일)는 카카오 OAuth를 타지 않고 `LoginBlockedError`로 끝난다 — 두 예외 모두 종료코드는 0이 아니지만 `main()`의 크래시 알림(`/retry_publish` 포함)은 보내지 않는다. 차단은 날짜가 바뀌거나, 저장된 세션으로 로그인되거나, 수동 로그인이 성공하면 풀린다. **수동 로그인 절차**: 저장소 루트에서 `.venv/bin/python scripts/tistory_login.py` → 보이는 창에서 직접 카카오 로그인(보안문제·2단계 인증 포함, '로그인 상태 유지' 체크) → 터미널에서 Enter. 관리 페이지 접근으로 확인한 뒤 세션을 저장하고 차단을 푼다. 스크립트는 아이디·비밀번호를 입력하지 않으며 `.pipeline_b.lock`을 잡으므로 자동 실행 중에는 거부된다. 캡차를 자동으로 풀거나 우회하는 코드는 넣지 않는다
- **텔레그램 재실행**: 09:00 발행·10:00 수정이 실패하면 알림 끝에 `/retry_publish`·`/retry_revise`가 붙는다. 누르면 `scripts/telegram_retry_bot.py`(launchd `com.blog-automation.telegram-bot`, 상시 실행, getUpdates 롱폴링)가 `run_pipeline_b.sh`를 다시 돌린다 — 2FA는 여전히 카톡에서 승인해야 한다. `TELEGRAM_CHAT_ID` 채팅의 10분 이내 명령만 받는다. 이 봇 토큰에 웹훅을 걸면 getUpdates가 막힌다
- **로그인 실패는 예외다**: `browser.login()` 실패 시 `LoginFailedError`가 올라가 종료코드가 0이 아니게 되고 알림이 나간다. 조용히 `return`하면 launchd가 성공으로 기록해 장애가 몇 달간 묻힌다(2026-05~09 실제 사례). 2FA 감지 시에도 즉시 알림이 나가고 승인 대기는 300초
- **LLM 토큰 예산**: Gemini 3.x는 추론(thoughts) 토큰을 먼저 쓰므로 `maxTokens`가 빠듯하면 응답 JSON이 `MAX_TOKENS`로 잘리고, 파서가 품질 0점으로 처리해 발행이 막힌다(검증 호출 800 → 4096으로 수정). 모델 교체 시 실행 로그의 `finishReason` 확인. 실제 모델은 컨테이너 `LLM_PROVIDER`(기본 `gemini`)가 고르며 현재 `gemini-3.8-flash` — `build_llm_request.js`의 Claude 모델은 예비용이다. 추론 토큰은 출력 단가로 청구되어 비용의 대부분을 차지한다(2026-11 실측: 글 1건 3호출, 추론 ≈ 출력의 2배). 검증 호출만 `thinkingConfig: { thinkingLevel: 'low' }`로 보낸다(`optionsFor('verification')`) — 2026-12-01 오프라인 비교에서 판정은 기본과 같고 호출당 비용 −22%·지연 절반이었다. 3.8-flash는 thinking을 끌 수 없다(minimal 미지원)
- **Google 검색은 Research 단계가 따로 한다**: 장문 글을 한 번에 쓰라는 요청에는 `google_search`를 붙여도 Gemini가 검색을 고르지 않는다(2026-11 저장 실행 32건 모두 0회, 검색을 지시해도 0회). 그래서 `Route Prompt → Build Research Request → Research Request → Check Research → Research Request (Retry) → Apply Research → Build LLM Request (Content Gen)`로 짧은 사실 확인 호출(`thinkingLevel: low`, 한도 2048 — 1024는 생각 토큰에 잘림)을 먼저 하고, 검색한 결과만 user_message 끝 '검색으로 확인한 최신 사실' 섹션에 넣는다. 생성 요청에는 `google_search`가 없다. 검색 0회면 1회 재시도하고, 그래도 0회면 `research_warning`을 남기고 사실 없이 생성하며, 시트 비고(Y열)에 `[Grounding 미실행]`을 붙인다(기존 비고는 지우지 않고 뒤에 붙이며, 다시 생성해 검색되면 그 표시만 뗀다. 09:30 헬스 체크가 지난 24시간 건수를 블로그별로 알린다). 재시도는 IF로 가르지 않는다 — 두 갈래를 한 노드로 모으면 n8n v1이 그 노드를 갈래마다 실행한다(입력 2개인 `Build Verify Request`가 글 1건에 두 번 도는 이유). 그래서 재시도 노드는 늘 실행되고, 검색한 항목은 과금 없는 `countTokens`로만 지나간다. grounding 출처 URL은 리다이렉트 주소라 references에 넣지 않는다
- JSON의 `jsCode`에 코드를 넣을 때 줄바꿈이 이중 이스케이프되면 코드 전체가 주석 한 줄이 되어 조용히 죽는다. 넣은 뒤 `node --check`로 문법 확인
- 키워드 자동 등록: launchd 00:00이 `--auto-register --discover-limit 3`으로 실행. 등록 1건당 Pipeline A가 SerpAPI를 1회 쓰므로(무료 플랜 월 250건) 건수 조절은 `--discover-limit`으로
- **AI-Brain 용어 → 키워드**: `--generate-term-keywords`는 `AI브레인용어` 탭에서 키워드를 역방향 생성한다. GSC 발굴은 '이미 노출된 쿼리'만 주므로 트래픽 없는 주제가 영원히 빠지는데(트래픽 없음 → 키워드 없음 → 글 없음 → 트래픽 없음), 볼트 용어는 트래픽과 무관한 시드라 그 루프를 끊는다. `혼동포인트`의 `A ≠ B` 형식(376/381건)에서 비교 글 주제가 나온다. 실측 381건 → 후보 468건. GSC 발굴과 같은 중복·B2C 필터를 쓴다 — 기준이 갈리면 Pipeline A가 중복으로 버린다
- **AI-Brain 용어 주입**: 시트 `AI브레인용어` 탭(용어·별칭·한줄정의·혼동포인트·출처)을 `Sheets Read (Brain Terms)`가 읽고, `Route Prompt`가 키워드와 매칭되는 용어를 최대 3건까지 user_message에 넣는다. 원본은 Google Drive 옵시디언 볼트 `AI-Brain/10_Terms`이고, `python scripts/sync_brain_terms.py`(`.env`의 `BRAIN_VAULT_FOLDER_ID`, `--dry-run` 지원)로 탭을 갱신한다 — 서비스 계정에 볼트 폴더가 읽기 권한으로 공유돼 있어야 함. n8n은 병렬 브랜치 실행 순서를 보장하지 않으므로 용어 노드는 `Reduce to Trigger → Sheets Read (Brain Terms) → Reduce Brain Terms → Sheets Read (Status=대기)`로 **직렬 배치**하고, 축약 노드가 뒤 노드의 중복 실행을 막는다
- **입력이 2개인 노드를 만들지 않는다**: n8n v1은 들어오는 갈래마다 노드를 한 번씩 실행한다. `Build Verify Request`가 URL Validation·Code Block Lint 두 곳에서 입력을 받아 글 1건에 검증 호출이 2번 나가고 2번째 Sheets Update가 paired item 오류로 끝났다(2026-11 실행 182~191 전부). 지금은 `Validate Structure → URL Validation → Code Block Lint → Build Verify Request` 직렬이고, `n8n/code_nodes/tests/workflow_graph.test.js`가 Merge·트리거 외 다중 입력을 막는다

### 설정

- `.env` (`.env.example` 참고) → `src/infrastructure/config.py`의 `Config.from_env()`. `config.validate()`는 기본 발행 모드에서만 호출됨
- 기능 플래그: `CWV_CHECK`(기본 true), `RETRY_FAILED`(기본 false). 알림은 `SLACK_WEBHOOK_URL` 또는 `TELEGRAM_*` 중 하나
- `site_profile.json`: 카테고리 매핑 + 키워드 분류 규칙. 파일이 없으면 기본값으로 동작

## Code Style

- Python 3.9 타깃(ruff `py39`, mypy 3.9). `X | None` 문법을 쓰려면 `from __future__ import annotations` 필요(기존 파일 방식)
- Line length 100, ruff rules E/F/W/I/N/UP/B/A/SIM, tests는 `N802` 면제
- Value Objects: `@dataclass(frozen=True)` / Use Cases: `XxxUseCase` 접미사 + 생성자 DI
- 로그/사용자 메시지는 한국어
- Commit: `feat(domain):`, `test(app):`, `fix(infra):`, `refactor(app):`, `fix(cli):` 등

## TDD & Quality Gates

domain/application 작업은 RED → GREEN → REFACTOR 순서로 하고, 사이클마다 커밋을 따로 남김. 완료 전 `make quality` 통과 필수 (unit 100% pass, domain+app coverage ≥ 80%, ruff 0, mypy 0, DDD 위반 0, n8n 노드 테스트·워크플로 동기화 통과).

## Agent Team Roles (`.claude/agents/`)

| Role | Scope |
|------|-------|
| `domain-architect` | `src/domain/`, `tests/unit/domain/` — TDD Inside-Out |
| `infra-builder` | `src/application/`, `src/infrastructure/`, `src/interface/` — domain 완료 후 |
| `test-runner` | 코드 변경 후 pytest + ruff + mypy 실행 |
| `quality-auditor` | 전체 완료 후 DDD 규칙 + 커버리지 검증 |

## Skill routing

When the user's request matches an available skill, invoke it via the Skill tool.

Key routing rules:
- Product ideas/brainstorming → invoke /office-hours
- Strategy/scope → invoke /plan-ceo-review
- Architecture → invoke /plan-eng-review
- Design system/plan review → invoke /design-consultation or /plan-design-review
- Full review pipeline → invoke /autoplan
- Bugs/errors → invoke /investigate
- QA/testing site behavior → invoke /qa or /qa-only
- Code review/diff check → invoke /review
- Visual polish → invoke /design-review
- Ship/deploy/PR → invoke /ship or /land-and-deploy
- Save progress → invoke /context-save
- Resume context → invoke /context-restore
