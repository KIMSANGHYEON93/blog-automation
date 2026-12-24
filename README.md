# 블로그 자동화 — 티스토리와 네이버

Google Sheets에서 키워드와 원고 상태를 관리하고, n8n이 초안을 생성·검증한다. Python 발행기는 품질과 중복 여부를 확인한 뒤 브라우저로 게시하고 결과를 시트에 기록한다. 운영자는 웹 대시보드에서 원고와 사진을 확인하고 발행 상태를 관리한다.

> **2026년 12월 22일 기준** 운영 중인 네이버 예약 발행은 [승인 방식](https://github.com/KIMSANGHYEON93/blog-automation/pull/43)을 사용한다. [PR #51](https://github.com/KIMSANGHYEON93/blog-automation/pull/51)의 품질 기반 자동 발행은 **미병합·미배포** 상태다. 기존 예약을 유지하며, 아래 전환 절차는 앞으로 할 일이다.

## 네이버 예약 발행 방식

| 항목 | 운영 중인 `master` | PR #51 적용 후 |
|---|---|---|
| 매일 11시 선택 기준 | 대시보드에서 자동 발행을 승인한 글 중 발행 가능한 글을 승인 순으로 선택 | 별도 자동 발행 승인 없이 발행대기 글을 시트 위쪽부터 검사한다. 사진 재시도 대상은 뒤로 보낸다. |
| 경험 문단 | ‘직접 해 보니’ 표시를 실제 경험으로 바꿔야 한다. | 새 초안에서 경험 입력을 요구하지 않는다. 기존 표시를 발행 시 제거하고 허위 경험은 계속 금지한다. |
| 품질과 한도 | 승인 후에도 발행 조건을 다시 확인한다. | 본문 3,000자 이상, 품질 70점 이상, 편집 후 재검증, 중복·사진·일일 한도를 확인한다. 수동 발행을 포함해 하루 최대 한 건이다. |
| 사진 | 승인 전에 AI 사진을 준비하고 누락을 확인한다. | 필요한 사진을 자동으로 준비한다. 누락된 원고는 건너뛰고 다음 후보를 확인한다. |
| 발행 실패 | 실패한 글의 승인과 결과를 확인한다. | 자동 발행이 확실히 실패하면 사유를 기록하고 다음 실행부터 새 원고 선택을 중단한다. |

예약 명령 이름은 두 버전 모두 `publish-approved`다. PR #51에서는 시트 AN열의 발행승인지문을 읽거나 쓰지 않는다. 자동 발행 승인 절차가 사라져도 검증 뒤 수정한 본문은 재생성하거나 검수 승인을 받아야 한다.

[후보 선택 코드](src/application/use_cases/publish_ready_post.py)는 실행당 최대 세 원고의 사진을 준비한다. 상한에 도달해도 준비된 글은 계속 검사한다. 일시 오류만 발생한 글은 최초 시도 포함 글당 세 번까지 준비한다. 그 밖의 누락은 사진을 직접 올리거나 ‘사진 없이 진행’을 선택해야 한다. AI 사진 제외 유형에는 이 자동 생성을 적용하지 않는다.

## 전환 순서와 복구

1. **기존 예약 결과 확인** — 기존 예약을 그대로 둔다. 예정 시각이 지난 뒤 실제 게시물과 시트의 상태·주소·발행일·당일 건수를 대조한다. 결과가 불분명하면 전환과 재발행을 보류한다.
2. **대기열 정리** — 발행하지 않을 원고는 대시보드에서 ‘보관’해 보류 상태로 옮긴다. 기존 미승인 글도 새 방식에서는 후보가 되므로 남은 글의 순서, 수정 여부와 사진을 확인한다.
3. **병합 전 검증** — 최신 PR 커밋의 자동 검사와 변경 내역을 확인한다. 격리 환경에서 중복·한도·사진 누락, 실패 후 다음 날 차단, 재개와 저장 오류를 재현한다. 운영 버전과 n8n 워크플로, 예약 설정, 시트 및 보호 기록의 복구본을 확보한다.
4. **병합 후 배포 준비** — 병합 승인을 받은 뒤 병합 결과에서 품질 검사를 다시 실행한다. 별도 배포 승인 후 예약이 겹치지 않는 시간에 발행기와 대시보드를 같은 버전으로 맞춘다. 기존 n8n 워크플로를 같은 ID로 갱신하고 활성 상태와 생성 일정을 확인한다.
5. **배포 후 확인** — 대시보드와 예약 작업이 같은 보호 기록을 사용하는지 확인한다. 다음 정상 일정에서 초안 생성, 대상 선택, 사진, 실제 게시물 한 건, 시트 기록과 알림을 대조한다. 확인용으로 발행 명령을 추가 실행하지 않는다.
6. **장애 복구** — 아래 표에 따라 실제 게시 여부를 먼저 확인한다. 원인을 해결하고 미정산 건을 정리한 뒤 대시보드에서 재개한다. 재개는 다음 실행을 허용하며 품질 검사와 한도는 유지된다.
7. **롤백** — 중복 위험이나 기록 불일치가 계속되면 예약 실행을 멈추고 증거를 보존한다. 발행기·대시보드·워크플로와 설정을 이전 승인 버전으로 함께 복원한다. 최신 게시 내역을 유지하면서 시트와 기존 승인 지문을 대조하고, 이미 발행된 글이 후보에서 빠진 뒤에만 이전 예약을 다시 켠다.

| PR #51에서 관찰한 상황 | 확인 및 조치 |
|---|---|
| 잠금, 로그인 만료, 일일 한도 또는 사진 준비 실패 | 전체 자동 발행 중단 사유와 구분한다. 세션·한도·사진 상태를 확인한다. |
| 자동 발행 확정 실패 | 중단 사유가 재시작 뒤에도 남는다. 원인 해소 후 재개한다. 일반적인 수동 발행 실패는 기존 중단 상태를 유지한다. |
| 브라우저 응답 불명 | 해당 글을 결과 불명으로 기록해도 전체 자동 발행이 중단되는 것은 아니다. 실제 블로그를 수동 대조하기 전에는 해당 글을 다시 발행하지 않는다. |
| 보호 기록 저장 실패, 강제 종료 또는 시트 저장 결과 불명 | 보호 기록을 저장하지 못하면 발행하지 않는다. 호출 여부가 불명확하면 대기 상태만 믿고 보호를 해제하지 않는다. 게시 성공 후 저장이 실패했다면 원본 행의 발행완료·주소·발행일 및 당일 한도 집계까지 일치해야 재개와 수동 신규 발행이 가능하다. 손상된 보호 기록은 삭제하지 말고 정상본을 복구한다. |
| 중단 알림이 오지 않음 | 알림 날짜 저장 직후 종료되거나 전송 결과가 불명확하면 당일 알림이 누락될 수 있다. 대시보드와 실행 기록에서 직접 확인한다. |

구현은 [발행 처리](src/application/use_cases/publish_selected_post.py)와 [중단 기록 및 재개 검사](src/infrastructure/persistence/json_publish_pause.py)에서 확인할 수 있다.

## 개발 이력

| 시기 | 주요 변화 |
|---|---|
| 2026년 2월 말 | [저장소 초기화](https://github.com/KIMSANGHYEON93/blog-automation/commit/966eaf180686efd6e50e6be45ce8a790e7f2bf60) 후 도메인·애플리케이션·인프라·인터페이스의 [네 계층](https://github.com/KIMSANGHYEON93/blog-automation/commit/4a4a6bf29d1aaf09f60ccd4cfa0fe2b769112a98)을 구현하고 [n8n 생성 흐름](https://github.com/KIMSANGHYEON93/blog-automation/commit/f852b311902d578724498088e5df4379c3023588)을 연결했다. |
| 3~4월 | 티스토리 발행 단계에 HTML 최적화를 적용하고 [중복 키워드 판정](https://github.com/KIMSANGHYEON93/blog-automation/commit/b3dcb20fbcc6f809d3e584cf12701ea2434e599c), 실패 복구, [반응형 이미지와 주요 이미지 우선 로딩](https://github.com/KIMSANGHYEON93/blog-automation/commit/88c65066947950baaac2f3b0ce5032b09ba15062)을 개선했다. |
| 9월 | 네이버 발행과 웹 대시보드를 추가하고 [발행 결과 불명 표시](https://github.com/KIMSANGHYEON93/blog-automation/commit/c45b2316d915d6ac6ef4bf33cf30b96df364b19e)와 [게시 후 자동 점검](https://github.com/KIMSANGHYEON93/blog-automation/commit/258150485115bbda08ae89bd2fade73a29e2e808)을 도입했다. |
| 10월 | [통합 대시보드](https://github.com/KIMSANGHYEON93/blog-automation/commit/ca25dd90ab91b3f52d2da2d9a8495ce230051a4c)에서 블로그를 전환할 수 있게 했다. [직접 올린 사진 미리보기](https://github.com/KIMSANGHYEON93/blog-automation/commit/028a6830499ebbb6736a6673bfbfcae6f4e95329)와 로그인 세션 확인을 개선했다. |
| 11월 | [지속적 통합 검사](https://github.com/KIMSANGHYEON93/blog-automation/commit/2b1647000677ed947224d95b5267be19b2c12bee), [네이버 경험 문단 입력](https://github.com/KIMSANGHYEON93/blog-automation/pull/20), [목록 페이지 처리와 캐시](https://github.com/KIMSANGHYEON93/blog-automation/commit/86eb559102c18fd63cd6fd9599896aadd8640ce9)를 추가했다. |
| 12월 | [승인 예약](https://github.com/KIMSANGHYEON93/blog-automation/pull/43), [사진 사전 준비와 누락 경고](https://github.com/KIMSANGHYEON93/blog-automation/pull/46), [첫 이미지 우선순위 수정](https://github.com/KIMSANGHYEON93/blog-automation/pull/49)을 반영했다. [PR #50](https://github.com/KIMSANGHYEON93/blog-automation/pull/50)에서 운영 지표를 갱신했다. PR #51은 위 전환 절차가 남아 있다. |

[전체 커밋 이력](https://github.com/KIMSANGHYEON93/blog-automation/commits/master/) · [운영 진행 현황](https://github.com/KIMSANGHYEON93/blog-automation/blob/0523ea42bc33b02e9d490bf0585833054f7d3b95/process.md) · [운영 프로젝트 리뷰](https://github.com/KIMSANGHYEON93/blog-automation/blob/0523ea42bc33b02e9d490bf0585833054f7d3b95/PROJECT_REVIEW.md)

## 검증 결과를 읽는 법

| 기준 | 검증 범위와 결과 |
|---|---|
| PR #50 문서의 운영 기준 | 코드 `2bb6649`에서 단위 1,817건과 n8n 152건 통과. 도메인·애플리케이션 커버리지 97.23%. 12월 21일 시트 백업에는 티스토리 399건, 네이버 18건이 발행완료로 기록됐다. |
| [PR #51 기능 커밋](https://github.com/KIMSANGHYEON93/blog-automation/commit/4b3c8cc5912244c77d0285d353171716d9885148) 담당자 보고 | 전체 단위 테스트 1,857건과 n8n 테스트 152건 통과. |
| PR #51 독립 검토 보고 | 별도 검증 700건과 장애 시나리오 12조합을 확인했다. 전체 테스트 수에 더하지 않는다. 운영 배포 결과는 아직 없다. |

## 개발 환경과 빠른 시작

Python 3.9 이상과 Node.js를 준비한다. 저장소 루트에서 격리된 환경을 만들고 외부 발행 없이 단위 검사부터 실행한다.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
make test-unit
make test-n8n
```

실제 연동은 [실행 방법](docs/EXECUTION_GUIDE.md)과 [시트 구조](docs/SHEETS_GUIDE.md)를 확인한 뒤 설정한다. 계정 정보, 인증 파일, 운영 백업은 저장소에 올리지 않는다.

## 코드 구조

- [도메인](src/domain/)에서 원고 상태와 발행·사진 정책을 정의한다.
- [애플리케이션](src/application/)에서 생성 후 검증, 발행, 수정과 복구 절차를 조합한다.
- [인프라](src/infrastructure/)에서 브라우저, 시트, 알림과 로컬 저장소를 연결한다.
- [인터페이스](src/interface/)에서 명령행과 웹 대시보드를 제공한다. [n8n](n8n/)은 생성 워크플로와 프롬프트를 관리한다.

## 티스토리 CLI 명령어

기본 명령은 실제 글을 발행한다. 복구·수정·동기화 명령도 운영 데이터를 바꿀 수 있다.

```bash
python -m src.interface.cli                   # 기본 발행 (고스트 복구 → 발행 → CWV)
python -m src.interface.cli --revise          # 수정대기 글 업데이트
python -m src.interface.cli --check-index     # Google 색인 상태 점검
python -m src.interface.cli --submit-index    # Indexing API 요청 (기본 꺼짐: INDEXING_API_ENABLED)
python -m src.interface.cli --generate-sitemap # sitemap.xml 생성
python -m src.interface.cli --status          # 블로그 현황 대시보드
python -m src.interface.cli --discover-keywords # GSC 키워드 발굴
python -m src.interface.cli --sync-categories  # 카테고리 동기화
python -m src.interface.cli --recover-failed   # 실패 글 일괄 복구
python -m src.interface.cli --publish-pages    # AdSense 필수 페이지 발행
```

## 테스트 & 품질

```bash
make test-unit      # 단위 테스트
make coverage       # 커버리지 (80%+ 필수)
make lint           # ruff 린트
make typecheck      # mypy 타입 체크
make validate-ddd   # DDD 레이어 규칙 검증
make quality        # 전체 품질 게이트
```

| 게이트 | 기준 |
|--------|------|
| 단위 테스트 | 100% pass |
| 커버리지 | domain+app ≥ 80% |
| 린트 (ruff) | 0 warnings |
| 타입 (mypy) | 0 errors |
| DDD 레이어 위반 | 0 violations |

## 문서 목록

| 문서 | 설명 |
|------|------|
| [실행 방법 가이드](docs/EXECUTION_GUIDE.md) | 설치, 실행, CLI, 자동화, 트러블슈팅 |
| [Google Sheets 가이드](docs/SHEETS_GUIDE.md) | 시트 구조, 컬럼 설명, 상태 흐름, 운영법 |
| [마스터 플랜](masterplan_v2.3.md) | Phase 1~7 전체 설계 |
| [SEO 설정 가이드](SEO_SETUP_GUIDE.md) | GSC, 네이버 서치어드바이저 등록 |
| [AdSense 페이지 가이드](ADSENSE_PAGES_GUIDE.md) | 필수 페이지 자동 발행 |
| [성과 대시보드](DASHBOARD.md) | 발행 현황, KPI |
| [프로젝트 리뷰](PROJECT_REVIEW.md) | 현재 브랜치의 프로젝트 요약 |
| [개발 프로세스](process.md) | 현재 브랜치의 개발 이력 |
| [CLAUDE.md](CLAUDE.md) | Claude Code 에이전트 설정 |

## 라이선스

Private Project — All Rights Reserved
