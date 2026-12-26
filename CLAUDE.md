# Project: commander (Total Commander 스타일 듀얼 패널 파일 관리자)

## 개요
키보드 중심 조작의 듀얼 패널 파일 관리자 (macOS 우선, 크로스 플랫폼 지향).

## 스택
- 패키지 요구사항: Python 3.11 이상 + PySide6 (Qt). 현재 CI에서 검증하는 Python 버전은 3.13이며, 다른 버전의 지원이 CI로 검증된 것은 아니다.
- 원격: `ftplib` (FTP), `paramiko` (SFTP)
- 패키지/환경 관리: `uv` + `uv.lock` (기존 `pip` optional-dependencies 호환 유지)
- 패키징: PyInstaller (`packaging/build_mac.sh`, `packaging/build_win.ps1`, `packaging/dir_size.c`)
- 테스트 / 린트 / 타입 / 보안: `pytest`, `pytest-qt`, `pytest-timeout`, `pytest-cov`, `hypothesis`, `ruff` (보안 `S` 규칙 포함), `mypy` (UI 비의존 모듈 24개), `vulture`, `pip-audit`

## 실제 디렉터리 구조
```
src/commander/
  __init__.py          # 패키지 버전 (`__version__`)
  __main__.py          # 진입점 (`python -m commander`)
  app.py               # MainWindow: 명령 핸들러, 메뉴/단축키(QAction), 충돌·큐·Quick View·명령줄 배치, 격리 스모크(`--smoke-check`)
  archive.py           # zip/tar(.gz/.bz2/.xz) 탐색·추출·생성(create), 한글 ZIP 인코딩 감지 (UI 비의존)
  bootstrap.py         # 플랫폼 초기화(macOS 앱 이름, Windows AppUserModelID), 앱 아이콘, Qt 한국어 번역 로더
  checksum.py          # SHA-256/SHA-1/MD5 계산, 체크섬 목록 작성·파싱·검증 (UI 비의존)
  commands.py          # 명령 표: id·메뉴·기본 단축키 (플랫폼별), 단축키 충돌 검사 (UI 비의존)
  compare.py           # 폴더 비교(differing_names), 파일 동일성, 줄 단위 좌우 정렬 diff (UI 비의존)
  descriptions.py      # descript.ion 파일 설명 읽기/쓰기 (UTF-8/BOM/CP949) (UI 비의존)
  dialogs.py           # 공용 TextDialog (결과 텍스트 표시·복사·저장)
  diff_dialog.py       # 좌우 나란히 파일 내용 비교 대화상자
  duplicates.py        # 중복 파일 스캔 및 안전한 휴지통 삭제 계획 (UI 비의존)
  duplicates_dialog.py # 중복 파일 검토·선택 대화상자 (`_ScanThread` 소유)
  file_actions.py      # 연결 프로그램 실행, 내부 파일 연결 편집, 텍스트/이미지 인쇄
  file_encoding.py     # 파일 MIME Base64 인코드/디코드 (UI 비의존)
  file_parts.py        # 파일 분할/결합 (JSON 목록 + 조각별 SHA-256) (UI 비의존)
  job_history.py       # 백그라운드 작업 결과 보고서(JobReport) 및 이력 대화상자
  job_paths.py         # 동시 실행 백그라운드 작업 간 경로 충돌 검사 (UI 비의존)
  native_size.py       # macOS 네이티브 폴더 크기 헬퍼 래퍼 (UI 비의존)
  navigation_history.py # 탭별 방문 폴더 뒤로/앞으로 기록 (UI 비의존)
  ops.py               # 로컬 파일 작업·충돌 정책·폴더 용량 계산(dir_size)·캐시 관리 (QtCore 휴지통만 사용)
  panel.py             # FilePanel, _Tab, _View(키·드래그 앤 드롭), _LocalModel, _SortProxy, 빠른 필터, 패턴 선택, 상태줄
  preview.py           # 인코딩 판별, hex 덤프, 조각 단위 리더 (UI 비의존)
  preview_widget.py    # 텍스트/hex/이미지/PDF 미리보기 위젯 (F3 뷰어와 Quick View 공용)
  properties.py        # 파일 속성·점유 공간 계산 및 심볼릭 링크 안전 속성 변경 (UI 비의존)
  properties_dialog.py # 속성 / 속성 변경 대화상자
  queue_panel.py       # 하단 큐 패널: 백그라운드 Job별 진행률·속도·남은 시간, Pause/Cancel
  remote.py            # FtpClient, SftpClient (동일 메서드 인터페이스, 임시 파일 경유 전송, UI 비의존)
  rename.py            # 다중 이름 변경 계획(plan / plan_names) 및 임시 이름 경유 적용 (UI 비의존)
  rename_dialog.py     # F2 다중 이름 변경 대화상자 (실시간 미리보기)
  search.py            # 글롭/부분 문자열 재귀 파일 검색 제너레이터, 파일 내용 검색(contains) (UI 비의존)
  search_dialog.py     # Ctrl+F 검색 대화상자 (스트리밍 결과, 패널 내보내기, 다중 작업)
  settings.py          # 사용자 설정(settings.json) 로드/검증/저장 (UI 비의존)
  settings_dialog.py   # 설정 대화상자 (일반 / 단축키 / 사용자 도구)
  shell.py             # Finder/탐색기에서 보기, 터미널 열기, 사용자 도구 argv 구성, 명령줄 실행 (UI 비의존)
  sync.py              # 폴더 동기화 계획(scan)과 실행(apply) (UI 비의존)
  sync_dialog.py       # 폴더 동기화 검토 대화상자 (`_ScanThread` 소유)
  theme.py             # 시스템/밝게/어둡게 테마 적용
  transfer.py          # 로컬 복사/이동 엔진: 바이트 진행률(Stats), 일시정지/취소(Control), 폴더 병합 (UI 비의존)
  update_actions.py    # MainWindow 업데이트 확인/다운로드/설치 액션 믹스인
  updater.py           # GitHub Releases 최신 버전 조회, 에셋 다운로드·스테이징, OS별 교체·재실행 (UI 비의존)
  viewer.py            # F3 뷰어 / Space 빠른 미리보기 / F4 에디터 (1MB 이하 UTF-8만 편집 허용)
  workers.py           # Job, Worker, SearchWorker, DirSizeWorker, UpdateCheck/DownloadWorker (`_size_workers` 정리 대상)
  workspace_dialog.py  # 이름 붙인 작업 공간 저장·복원·삭제 대화상자
  workspaces.py        # 작업 공간 상태 검증 및 원자적 저장/로드 (UI 비의존)
packaging/
  launcher.py          # PyInstaller 진입점
  dir_size.c           # macOS fts 기반 논리 크기 계산 네이티브 헬퍼
  build_mac.sh         # commander.app(Info.plist 버전 주입) / .zip / .dmg 빌드 (INSTALL_APP=0 기본)
  build_win.ps1        # Windows commander.exe / commander-win64.zip 빌드
.github/workflows/
  release.yml          # Windows & macOS 자동 검증·패키징(스모크·번들·서명 검증) 및 Release 업로드
.githooks/
  pre-commit           # ./scripts/check.sh 실행 훅 (`git config core.hooksPath .githooks`)
scripts/
  check.py             # 크로스 플랫폼 검증 게이트 (ruff + mypy + vulture + pytest/qt/cov/timeout/hypothesis + 격리 `--smoke-check`, `--audit` 시 pip-audit)
  check.sh             # 로컬 검증 래퍼 (`scripts/check.py` 호출)
  run.sh               # 기존 프로세스 정리 후 최신 코드 실행 (`--app` 시 INSTALL_APP=1 빌드·설치)
tests/                 # 단위, 오프스크린 UI 통합, 구조 계약 테스트(`test_architecture.py`)
CHANGELOG.md           # 릴리스 이력 및 완료된 MVP/로드맵 기록
```

## 핵심 명령 (하네스)
```sh
uv sync --extra dev --extra packaging  # uv.lock 기준 개발·패키징 환경 동기화 (버전 변경 시 uv lock)
./scripts/check.sh           # 로컬 오프라인 검증 게이트 (ruff + mypy + vulture + pytest/cov + 격리 스모크)
python scripts/check.py --audit  # CI와 동일하게 pip-audit 취약점 점검까지 포함 실행
git config core.hooksPath .githooks  # 저장소 버전 관리 pre-commit 훅 활성화
./scripts/run.sh             # 기존 실행 중인 앱 종료 후 소스 직접 실행
./scripts/run.sh --app       # INSTALL_APP=1 재빌드 후 /Applications/commander.app 설치·실행
```

## 아키텍처 불변식 (Invariants) & 주의사항 (Gotchas)

1. **패널 3모드 일관성 (`로컬` / `in_archive` / `in_remote`)**
   - 모든 패널·윈도우 기능 추가/수정 시 반드시 3가지 모드에서의 동작을 확인한다:
     - **로컬**: `_SortProxy(_LocalModel)` 사용, 모든 파일 작업(F2~F8, Ctrl+F) 가능.
     - **압축 (`in_archive`)**: `arch_model`(`QStandardItemModel`) 사용, 읽기/F5 추출만 가능(수정 작업 거부), 폴더 용량은 압축 엔트리 합산으로 즉시 표시.
     - **원격 (`in_remote`)**: `arch_model` 사용, 탐색 및 F5 업로드/다운로드 가능.
     - **평면 보기 (`flat`)**는 4번째 모드가 아니라 로컬 모드의 표시 방식이다: `arch_model`에 상대 경로를 나열하지만 `selected_paths()`/`current_path()`는 실제 로컬 경로를 돌려준다. 패널 코드에서 "행 목록 모델인가"는 `_raw_rows is not None`으로, "로컬이 아닌가"는 `in_archive or in_remote`로 구분한다.
   - `tests/test_architecture.py`가 압축·원격 모드에서 쓰기 명령 거부와 `..` 최상단 고정을 계약 테스트로 검증한다.
2. **목록 정렬 및 `..` 최상단 고정**
   - 로컬(`_SortProxy`), 압축, 원격 모든 모드와 모든 컬럼/정렬 방향(오름·내림차순)에서 첫 번째 행(`row 0`)은 항상 `..`이어야 하며, 그 아래로 폴더 → 파일 순서를 유지한다.
   - `panel.model`은 외부에 프록시 인덱스 기준으로 `index()`, `filePath()`, `fileName()`, `isDir()`, `size()`를 일관되게 노출해야 한다 (`_fs_model` 소스 인덱스와 혼용 금지).
3. **Qt / PySide6 스레딩 & UI 경계 규칙**
   - UI 비의존 모듈은 `PySide6.*`를 import하지 않는다(`ops.py`의 `PySide6.QtCore` 휴지통 호출만 예외). `tests/test_architecture.py`가 AST로 강제한다.
   - `QFileSystemModel`은 비동기이므로 `rowsInserted`/`directoryLoaded`가 여러 번 발생한다. 이미 실행 중인 `DirSizeWorker`를 불필요하게 재시작하지 않는다.
   - `QThread`가 실행 중일 때 프로세스가 종료되면 `SIGABRT (exit 134)`가 발생하므로 `workers.py`의 모든 `QThread` 서브클래스는 `_size_workers`에 등록하고, 대화상자 소유 `_ScanThread`는 `done()`에서 `cancel()` + `wait()`한다 (`tests/test_architecture.py`가 AST로 검사).
   - 64비트 바이트 크기를 Qt `Signal`로 전달할 때는 32비트 C++ `int` 오버플로를 피하기 위해 `Signal(str, object)` / `Signal(object, object)`를 사용한다 (`tests/test_architecture.py`가 AST로 검사).
   - `Job`의 진행 상황은 시그널로 보내지 않고 큐 패널 타이머가 `job.stats`를 폴링한다. 워커 스레드에서 사용자에게 물어야 할 때는 `Job.ask` → `conflict` 시그널 → UI 스레드의 `Job.answer` 경로만 사용한다 (워커 스레드에서 위젯·대화상자 직접 호출 금지).
   - 원격(FTP/SFTP) 클라이언트는 스레드 안전하지 않으므로 탐색과 전송이 동시에 같은 연결을 쓰게 만들지 않는다.
   - 백그라운드 폴더 용량 스캔(`DirSizeWorker`)은 숨김 폴더(`.*`)를 건너뛰고, 1차 빠른 스캔(`max_dirs=60`) 후 대용량 폴더만 2차 정밀 스캔하여 체감 지연을 막는다.
4. **보안, 격리 및 안전성**
   - 파괴적 파일 작업(삭제/덮어쓰기)은 확인 대화상자를 거친다. 테스트에서 파일 생성·변경·삭제는 `tmp_path` 등 격리된 경로에 한정한다.
   - `MainWindow`는 `cache_file=None`이 기본이며(`main()`만 실제 `ops.CACHE_FILE` 전달), `tests/conftest.py`의 autouse 픽스처가 휴지통·외부 실행·`ops.CACHE_FILE`·`_default_initial_dir`·열린 창·백그라운드 워커를 모두 격리·정리한다. 이 스텁을 우회하지 않는다.
   - `commander --smoke-check`는 빈 캐시와 임시 폴더로 기동·정렬·`DirSizeWorker` 계산을 결정적으로 확인하며 실제 사용자 파일을 건드리지 않는다. 패키징된 앱에서는 `qtbase_ko.qm` 로드 성공까지 검증한다.
   - 드롭 이벤트는 항상 `CopyAction`으로 응답한다 (이동은 앱이 직접 수행). 드래그 소스가 원본을 스스로 지우게 두지 않는다.
   - 압축 해제 및 원격 파일명 처리 시 경로 탈출(`..`, `/`, `\`, `\0`)과 로컬 심볼릭 링크 덮어쓰기 공격을 차단한다.
5. **명령·단축키·문구**
   - 새 명령은 `commands.py`의 표에 추가하고 `MainWindow.__init__`의 `handlers`에 연결한다. `app.py`와 `panel.py`에서 `QShortcut`을 직접 만들지 않는다(`viewer.py`·`diff_dialog.py` 같은 독립 대화상자 내부 전용 단축키는 허용, `tests/test_architecture.py`가 검사).
   - macOS에서 Qt의 `Ctrl`은 Command 키다. `Cmd+Q`/`Cmd+M`/`Cmd+H`처럼 시스템이 쓰는 조합을 기본값으로 주지 않는다 (`test_default_shortcuts_are_unique_and_parse`가 검사).
   - 사용자에게 보이는 UI 문구는 한국어로 쓴다. UI 비의존 모듈의 사용자용 도메인 검증 예외 메시지는 한국어를 허용하며, 저수준 OS·프로토콜 예외는 영어를 유지한다.
   - 사용자 도구는 셸을 거치지 않고 인자 단위로 치환한다(`shell.tool_argv`). 셸 실행은 사용자가 명령줄에 직접 입력한 문자열에만 쓴다.

## 작업 및 커밋 규칙
- 코드 작업 완료 후 패치 버전을 올리고 검증·커밋한 뒤 **먼저 `main`만 푸시**해 양 플랫폼 CI 통과를 확인하고, 그다음 `v<버전>` 태그를 푸시해 릴리스한다 (`AGENTS.md` 참조).
- 파일을 변경하는 작업은 `TASKS.md`에 활성 상태를 갱신하고, 완료된 릴리스 기록은 `CHANGELOG.md`에 남긴다. 읽기 전용 조사에는 파일 변경이나 커밋을 요구하지 않는다.
- 코드 작성 전 관련 파일을 먼저 읽고, 전체 재작성보다 부분 수정(Edit)을 선호한다.
- UX 동작 방식(자동 실행 vs 단축키 트리거 등)이 모호하면 구현 전에 짧게 질문해 확정한다.
- 완료 선언 및 커밋 전 `./scripts/check.sh`(`python scripts/check.py`)를 실행해 `ruff` + `mypy` + `vulture` + `pytest`(커버리지·`pytest-qt`·`pytest-timeout`·`hypothesis`) + 격리 `--smoke-check` 통과를 확인한다. `pyproject.toml` 버전이나 의존성 변경 시 `uv lock`으로 `uv.lock`도 갱신한다. `mypy`는 Windows 분기 변경 시 `--platform win32`도 함께 확인한다.
- 커밋 첫 줄은 `type: 변경 이유` (`feat`/`fix`/`chore`/`test`/`docs`)로 작성한다. 필요한 배경과 `Tested:`, `Not-tested:`, `Constraint:` 등 Git trailer를 본문에 추가한다.
