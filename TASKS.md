# TASKS

활성 작업 상태와 핵심 제약의 단일 출처. 지난 릴리스와 완료 로드맵 이력은 `CHANGELOG.md`를 참고한다.
상태: `[ ]` 대기 / `[~]` 진행 중 / `[x]` 완료

## 현재 상태
- **버전**: `v0.3.51` (`pyproject.toml`, `src/commander/__init__.py`) — macOS·Windows 빌드, macOS 서명 및 세 배포 에셋 게시 확인
- **원격 저장소**: https://github.com/sungback/commander (`origin/main`)
- **최근 완료**: `v0.3.51` 릴리스 게시 (도구 체인 도입·Windows 프로세스 트리 취소 수정·취소/오류 동시 표시·비동기 상태 표시줄 테스트 안정화 포함)
- **검증 명령**:
  - `./scripts/check.sh` — `ruff` + `mypy` + `vulture` + `pytest`(커버리지·`pytest-qt`·`pytest-timeout`·`hypothesis`) + 격리 `--smoke-check`
  - `python scripts/check.py --audit` — 위 검증 + `pip-audit` 의존성 취약점 점검 (CI 동일)
  - `./scripts/run.sh` — 소스 직접 실행 (`--app` 시 `INSTALL_APP=1` 빌드·설치·실행)

## 활성 / 대기 작업
- [x] `v0.3.51` 2단계 릴리스: `main` CI(`51914559089`) 양 플랫폼 통과 후 `v0.3.51` 태그 CI(`51932237080`), macOS Developer ID 서명(`commander.app`·`commander-dir-size`)·`qtbase_ko.qm`·패키지 `--smoke-check`·에셋 3개(`commander-win64.zip`, `commander.dmg`, `commander.zip`) 게시 확인
- [x] `v0.3.50` 태그 CI(`51911954881`) macOS 키보드 탐색 테스트 실패로 릴리스 미게시: 폴더 크기와 상태 표시줄의 비동기 갱신 시점 차이. `v0.3.51`에서 테스트 대기 조건 수정 후 재검증
- [x] `v0.3.49` 태그 CI(`51907907437`) 양 플랫폼 빌드·macOS 서명·에셋 3개 확인
- [x] 테스트에서 동일한 창 생성 도우미와 창·워커 정리 fixture를 공통화
- [x] 검색 대화상자의 미사용 속성과 테스트 전용 테마 판별 함수를 제거하고 테마 테스트의 팔레트 검증 유지
- [x] `v0.3.48` 2단계 릴리스: `main` CI(`51906206545`) 양 플랫폼 통과 후 `v0.3.48` 태그 CI(`51906625448`), macOS Developer ID 서명·`Info.plist` 버전·`qtbase_ko.qm`·패키지 `--smoke-check`·에셋 3개(`commander-win64.zip`, `commander.dmg`, `commander.zip`) 확인
- [ ] macOS/Windows 실기기 GUI 및 자동 업데이트 검증 (`docs/release-device-checklist.md`, 별도 테스트 환경 필요)

## 활성 결정 / 제약
- **릴리스 절차**: 버전·작업 현황을 갱신하고 검증한 뒤 main과 태그를 푸시하며, 태그 CI·서명·에셋을 확인한다.
- **원격 기능(6단계)**: 확장하지 않고 기존 FTP/SFTP 탐색·전송(임시 파일 경유, 미지원 서버 시 안전 실패)을 유지한다.
- **파일 메뉴 기능**: 로컬 항목 대상. 분할 파일은 Commander 전용 JSON 목록 + 조각별 SHA-256, 인코드/디코드는 MIME Base64, SFV 텍스트는 UTF-8, `descript.ion`은 UTF-8/BOM/CP949(단일 행) 지원.
- **테스트 격리**: `tests/conftest.py`가 휴지통·외부 실행·`ops.CACHE_FILE`·`_default_initial_dir`·열린 창·`DirSizeWorker`를 격리·정리한다. `MainWindow`의 기본 `cache_file`은 `None`이다.
- **폴더 용량 캐시**: `~/.config/commander/dir_sizes_v2.json` 사용(이전 캐시 미사용). macOS 큰 폴더는 `commander-dir-size` 네이티브 헬퍼, 실패/미지원 환경은 Python 복귀.
- **복사 성능**: 내장·외장 반복 측정에서 일관된 개선이 없어 기존 1MiB 청크 복사 방식 유지 (`docs/copy-performance.md`).
- **알려진 한계**: 취소 시 이미 처리된 항목은 롤백되지 않으며, 원격 전송·압축 추출은 첫 오류에서 중단된다. 점유 공간은 `st_blocks` 제공 플랫폼에서만 표시된다.
- **Git 훅**: 저장소에 `.githooks/pre-commit`을 포함하며 `git config core.hooksPath .githooks`로 활성화한다.
- **CI vs 실기기 검증**: CI·서명·에셋·패키징 `--smoke-check` 성공은 실제 마우스 드래그 앤 드롭, OS 휴지통 이동, Finder/탐색기·터미널 실행, 네이티브 다크 모드, 직전 버전에서 자동 업데이트 재실행 검증을 대체하지 않는다.
