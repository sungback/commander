import io
import json
import os
import tomllib
import urllib.request
import zipfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

import commander
from commander import updater
from commander.app import MainWindow


class _FakeResp:
    def __init__(self, body: bytes, headers: dict[str, str] | None = None):
        self._buf = io.BytesIO(body)
        self.headers = headers or {"Content-Length": str(len(body))}

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_version_matches_pyproject():
    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    assert commander.__version__ == data["project"]["version"]


def test_parse_version_and_is_newer():
    assert updater.parse_version("v0.2.0") == (0, 2, 0)
    assert updater.parse_version("1.10.2-beta1") == (1, 10, 2)
    assert updater.is_newer("v0.3.0", "0.2.0")
    assert not updater.is_newer("v0.2.0", "0.2.0")
    assert not updater.is_newer("0.1.9", "0.2.0")
    for bad in ["", "v", "abc", "1.x.0"]:
        with pytest.raises(ValueError):
            updater.parse_version(bad)


def test_resolve_install_target(tmp_path):
    app_exe = tmp_path / "commander.app" / "Contents" / "MacOS" / "commander"
    app_exe.parent.mkdir(parents=True)
    app_exe.write_text("", encoding="utf-8")
    assert updater.resolve_install_target("darwin", str(app_exe), frozen=True) == (
        tmp_path / "commander.app"
    ).resolve()
    assert updater.resolve_install_target("darwin", str(tmp_path / "python"), frozen=False) == Path(
        "/Applications/commander.app"
    )

    win_exe = tmp_path / "dist" / "commander" / "commander.exe"
    win_exe.parent.mkdir(parents=True)
    win_exe.write_text("", encoding="utf-8")
    assert updater.resolve_install_target("win32", str(win_exe), frozen=True) == win_exe.parent.resolve()
    with pytest.raises(RuntimeError):
        updater.resolve_install_target("win32", str(win_exe), frozen=False)


def test_fetch_latest_release(monkeypatch):
    payload = {
        "tag_name": "v0.3.0",
        "body": "Bug fixes and improvements",
        "html_url": "https://github.com/sungback/commander/releases/tag/v0.3.0",
        "assets": [
            {
                "name": "commander.zip",
                "browser_download_url": "https://example.com/commander.zip",
            },
            {
                "name": "commander-win64.zip",
                "browser_download_url": "https://example.com/commander-win64.zip",
            },
        ],
    }
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda *_a, **_k: _FakeResp(json.dumps(payload).encode("utf-8")),
    )
    mac_info = updater.fetch_latest_release(platform="darwin")
    assert mac_info.version == "0.3.0"
    assert mac_info.asset_name == "commander.zip"
    assert mac_info.download_url == "https://example.com/commander.zip"

    win_info = updater.fetch_latest_release(platform="win32")
    assert win_info.asset_name == "commander-win64.zip"


def test_updater_rejects_non_http_url_schemes(tmp_path):
    with pytest.raises(ValueError, match="unsupported URL scheme"):
        updater.fetch_latest_release(api_url="file:///etc/passwd", platform="darwin")

    bad_info = updater.ReleaseInfo(
        version="0.3.0",
        tag_name="v0.3.0",
        asset_name="commander.zip",
        download_url="file:///etc/passwd",
    )
    with pytest.raises(ValueError, match="unsupported URL scheme"):
        updater.download_and_stage(bad_info, dest_dir=tmp_path / "stage", platform="darwin")


def test_download_and_stage_mac_and_windows(tmp_path, monkeypatch):
    # Create a fake macOS commander.zip
    mac_zip_buf = io.BytesIO()
    with zipfile.ZipFile(mac_zip_buf, "w") as zf:
        zf.writestr("commander.app/Contents/MacOS/commander", "#!/bin/sh\n")
    mac_bytes = mac_zip_buf.getvalue()

    monkeypatch.setattr(urllib.request, "urlopen", lambda *_a, **_k: _FakeResp(mac_bytes))
    progress_calls: list[tuple[int, int]] = []
    info_mac = updater.ReleaseInfo(
        version="0.3.0",
        tag_name="v0.3.0",
        asset_name="commander.zip",
        download_url="https://example.com/commander.zip",
    )
    staged_mac = updater.download_and_stage(
        info_mac,
        dest_dir=tmp_path / "stage_mac",
        platform="darwin",
        progress=lambda d, t: progress_calls.append((d, t)),
    )
    assert staged_mac.name == "commander.app"
    assert (staged_mac / "Contents" / "MacOS" / "commander").is_file()
    assert progress_calls and progress_calls[-1] == (len(mac_bytes), len(mac_bytes))

    # Create a fake Windows commander-win64.zip
    win_zip_buf = io.BytesIO()
    with zipfile.ZipFile(win_zip_buf, "w") as zf:
        zf.writestr("commander/commander.exe", "MZ")
    monkeypatch.setattr(
        urllib.request, "urlopen", lambda *_a, **_k: _FakeResp(win_zip_buf.getvalue())
    )
    info_win = updater.ReleaseInfo(
        version="0.3.0",
        tag_name="v0.3.0",
        asset_name="commander-win64.zip",
        download_url="https://example.com/commander-win64.zip",
    )
    staged_win = updater.download_and_stage(
        info_win, dest_dir=tmp_path / "stage_win", platform="win32"
    )
    assert (staged_win / "commander.exe").is_file()


def test_apply_update_and_restart_spawns_helper(tmp_path, monkeypatch):
    import subprocess

    calls: list[list[str]] = []
    flags: list[int] = []

    class _DummyProc:
        def poll(self):
            return None

    def fake_popen(cmd, **kwargs):
        calls.append(list(cmd))
        if cmd[0] == "powershell.exe":
            flags.append(kwargs["creationflags"])
            # 실제 helper처럼 시작 표시 파일을 만든다
            (Path(cmd[-1]) / updater.HELPER_MARKER).touch()
        return _DummyProc()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    staged = tmp_path / "stage" / "extracted" / "commander.app"
    staged.mkdir(parents=True)
    target = tmp_path / "Applications" / "commander.app"

    updater.apply_update_and_restart(staged, target, platform="darwin", pid=12345)
    assert calls[-1][0] == "/bin/sh"
    assert calls[-1][4:] == ["12345", str(staged.resolve()), str(target.resolve()), str(staged.parent.parent.resolve())]

    # Windows: staged = …/stage/extracted/commander  (staged.name == "commander")
    staged_win = tmp_path / "stage" / "extracted" / "commander"
    staged_win.mkdir(parents=True)
    target_win = tmp_path / "AppData" / "commander"

    updater.apply_update_and_restart(staged_win, target_win, platform="win32", pid=12345)
    assert calls[-1][0] == "powershell.exe"
    ps_file = Path(calls[-1][calls[-1].index("-File") + 1])
    assert ps_file.is_file()
    raw = ps_file.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")  # PowerShell 5.1이 CP949로 오독하지 않도록 BOM
    ps_text = raw.decode("utf-8-sig")
    assert ps_text.isascii()
    assert "commander.exe" in ps_text
    assert "Move-Item" in ps_text  # 기존 exe 및 _internal 백업 폴더로 이동 로직 확인
    assert updater.HELPER_MARKER in ps_text
    # stage_root는 staged.parent("extracted").parent("stage") 여야 함
    assert ps_file.parent == (tmp_path / "stage")
    # DETACHED_PROCESS(0x8)가 아니라 숨은 콘솔 + Job 이탈로 띄운다
    assert flags[-1] & updater._CREATE_NO_WINDOW
    assert flags[-1] & updater._CREATE_BREAKAWAY_FROM_JOB
    assert not flags[-1] & 0x00000008


def test_apply_update_windows_breakaway_denied_falls_back(tmp_path, monkeypatch):
    import subprocess

    flags: list[int] = []

    class _DummyProc:
        def poll(self):
            return None

    def fake_popen(cmd, **kwargs):
        flags.append(kwargs["creationflags"])
        if kwargs["creationflags"] & updater._CREATE_BREAKAWAY_FROM_JOB:
            raise PermissionError(5, "Access is denied")
        (Path(cmd[-1]) / updater.HELPER_MARKER).touch()
        return _DummyProc()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    staged = tmp_path / "stage" / "extracted" / "commander"
    staged.mkdir(parents=True)
    updater.apply_update_and_restart(staged, tmp_path / "app", platform="win32", pid=1)
    assert len(flags) == 2 and not flags[1] & updater._CREATE_BREAKAWAY_FROM_JOB


def test_apply_update_windows_helper_failure_raises(tmp_path, monkeypatch):
    import subprocess

    killed: list[bool] = []

    class _DeadProc:
        def poll(self):
            return 1

    class _SilentProc:
        def poll(self):
            return None

        def kill(self):
            killed.append(True)

    staged = tmp_path / "stage" / "extracted" / "commander"
    staged.mkdir(parents=True)

    monkeypatch.setattr(subprocess, "Popen", lambda *_a, **_k: _DeadProc())
    with pytest.raises(OSError, match="exit code 1"):
        updater.apply_update_and_restart(staged, tmp_path / "app", platform="win32", pid=1)

    monkeypatch.setattr(subprocess, "Popen", lambda *_a, **_k: _SilentProc())
    with pytest.raises(OSError, match="did not start"):
        updater.apply_update_and_restart(staged, tmp_path / "app", platform="win32", pid=1, helper_timeout=0.3)
    assert killed == [True]


def test_ui_check_for_updates_flow(tmp_path, monkeypatch):
    from PySide6.QtTest import QTest

    app = QApplication.instance() or QApplication([])
    info_msgs: list[str] = []
    monkeypatch.setattr(QMessageBox, "information", lambda _p, _t, msg: info_msgs.append(msg))
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.Yes)

    # 1) Up-to-date release: silent check shows nothing, manual check shows up-to-date message
    same_rel = updater.ReleaseInfo(
        version=commander.__version__,
        tag_name=f"v{commander.__version__}",
        asset_name="commander.zip",
        download_url="https://example.com/commander.zip",
    )
    monkeypatch.setattr(updater, "fetch_latest_release", lambda **_k: same_rel)

    win = MainWindow()
    win.check_for_updates(silent_if_up_to_date=True)
    while win._update_worker is not None:
        QTest.qWait(10)
    assert info_msgs == []

    win.check_update_action.trigger()
    while win._update_worker is not None:
        QTest.qWait(10)
    assert len(info_msgs) == 1 and commander.__version__ in info_msgs[0]

    # 2) Newer release: downloads, stages, and invokes apply_update_and_restart
    new_rel = updater.ReleaseInfo(
        version="99.0.0",
        tag_name="v99.0.0",
        asset_name="commander.zip",
        download_url="https://example.com/commander.zip",
        notes="Major update",
    )
    staged_dir = tmp_path / "staged.app"
    staged_dir.mkdir()
    target_dir = tmp_path / "target.app"
    applied: list[tuple[Path, Path]] = []

    monkeypatch.setattr(updater, "fetch_latest_release", lambda **_k: new_rel)
    monkeypatch.setattr(updater, "resolve_install_target", lambda: target_dir)
    monkeypatch.setattr(
        updater,
        "download_and_stage",
        lambda _info, progress=None, cancel=None: (progress and progress(100, 100), staged_dir)[1],
    )
    monkeypatch.setattr(
        updater, "apply_update_and_restart", lambda s, t: applied.append((s, t))
    )
    monkeypatch.setattr(app, "quit", lambda: None)

    win.check_update_action.trigger()
    while win._update_worker is not None:
        QTest.qWait(10)
    assert applied == [(staged_dir, target_dir)]


def test_ssl_context_creates_valid_context():
    import ssl

    ctx = updater._ssl_context()
    assert isinstance(ctx, ssl.SSLContext)
    assert ctx.verify_mode != ssl.CERT_NONE


def test_ui_update_check_failure_is_silent_only_for_automatic_checks(monkeypatch):
    from PySide6.QtTest import QTest

    QApplication.instance() or QApplication([])
    errors = []
    monkeypatch.setattr(QMessageBox, "critical", lambda _p, _t, msg: errors.append(msg))

    def fail(**_kwargs):
        raise OSError("network unavailable")

    monkeypatch.setattr(updater, "fetch_latest_release", fail)
    win = MainWindow()
    for silent in (True, False):
        win.check_for_updates(silent_if_up_to_date=silent)
        assert win._update_worker is not None
        for _ in range(500):
            if win._update_worker is None:
                break
            QTest.qWait(10)
        assert win._update_worker is None
        assert errors == ([] if silent else ["OSError: network unavailable"])
    win.close()


@pytest.mark.skipif(os.name == "nt", reason="requires a POSIX shell")
@pytest.mark.parametrize("failure", ["copy", "backup", "install", "none"])
def test_macos_update_preserves_existing_app_on_move_failure(tmp_path, monkeypatch, failure):
    import subprocess

    staged = tmp_path / "stage" / "extracted" / "commander.app"
    staged.mkdir(parents=True)
    (staged / "version").write_text("new")
    target = tmp_path / "Applications" / "commander.app"
    target.mkdir(parents=True)
    (target / "version").write_text("old")
    binaries = tmp_path / "bin"
    binaries.mkdir()
    (binaries / "open").write_text("#!/bin/sh\nexit 0\n")
    (binaries / "ditto").write_text(
        '#!/bin/sh\n'
        'if [ "$FAIL_MOVE" = copy ]; then mkdir -p "$2"; exit 1; fi\n'
        'exec /bin/cp -R "$1" "$2"\n'
    )
    (binaries / "mv").write_text(
        '#!/bin/sh\n'
        'if [ "$FAIL_MOVE" = backup ] && [ "$1" = "$TARGET" ]; then exit 1; fi\n'
        'case "$1" in */new.app) [ "$FAIL_MOVE" = install ] && exit 1;; esac\n'
        'exec /bin/mv "$@"\n'
    )
    for executable in binaries.iterdir():
        executable.chmod(0o755)
    calls = []
    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "Popen", lambda cmd, **_kwargs: calls.append(cmd))
        updater.apply_update_and_restart(staged, target, platform="darwin", pid=99999999)
    env = os.environ | {"PATH": f"{binaries}:{os.environ['PATH']}", "FAIL_MOVE": failure,
                        "TARGET": str(target), "STAGED": str(staged)}
    subprocess.run(calls[0], env=env, timeout=10, check=failure not in ("backup", "copy"))
    assert (target / "version").read_text() == ("new" if failure == "none" else "old")
    assert not (target / "commander.app").exists()


@pytest.mark.skipif(os.name != "nt", reason="requires Windows PowerShell")
@pytest.mark.parametrize("failure", ["none", "copy", "backup", "install", "restore", "remove"])
def test_windows_helper_preserves_install_and_backup_on_failure(tmp_path, monkeypatch, failure):
    import subprocess

    stage = tmp_path / "stage with spaces" / "extracted" / "commander"
    target = tmp_path / "app with spaces"
    for root, version in ((stage, "new"), (target, "old")):
        (root / "_internal").mkdir(parents=True)
        (root / "commander.exe").write_text(version)
        (root / "_internal" / "version").write_text(version)
    commands = []

    class DummyProc:
        def poll(self):
            return None

    def fake_popen(cmd, **_kwargs):
        commands.append(cmd)
        (Path(cmd[-1]) / updater.HELPER_MARKER).touch()
        return DummyProc()

    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "Popen", fake_popen)
        updater.apply_update_and_restart(stage, target, platform="win32", pid=99999999)
    script = Path(commands[0][commands[0].index("-File") + 1])
    original = script.read_text(encoding="utf-8-sig")
    line, body = original.split("\n", 1)
    harness = r'''
function Start-Sleep { param($Seconds) }
function Start-Process { param($FilePath, $WorkingDirectory) }
function robocopy.exe {
    param($source, $dest)
    if ($source -ne $env:TEST_STAGE -or $dest -notlike '*app with spaces*') { throw 'bad arguments' }
    if ($env:TEST_FAILURE -eq 'copy') { $global:LASTEXITCODE = 8; return }
    Copy-Item -Path (Join-Path $source '*') -Destination $dest -Recurse -Force
    $global:LASTEXITCODE = 1
}
function Move-Item {
    [CmdletBinding()]
    param([string]$LiteralPath, [string]$Destination)
    if ($env:TEST_FAILURE -eq 'backup' -and $LiteralPath -eq (Join-Path $env:TEST_TARGET '_internal')) { throw 'backup failed' }
    if ($env:TEST_FAILURE -in @('install', 'restore', 'remove') -and $LiteralPath -like '*\new\_internal') { throw 'install failed' }
    if ($env:TEST_FAILURE -eq 'restore' -and $LiteralPath -like '*\backup\commander.exe') { throw 'restore failed' }
    Microsoft.PowerShell.Management\Move-Item @PSBoundParameters
}
function Remove-Item {
    [CmdletBinding()]
    param([string]$LiteralPath, [switch]$Recurse, [switch]$Force)
    if ($env:TEST_FAILURE -eq 'remove' -and $LiteralPath -eq (Join-Path $env:TEST_TARGET 'commander.exe')) { throw 'remove failed' }
    Microsoft.PowerShell.Management\Remove-Item @PSBoundParameters
}
'''
    script.write_text(line + "\n" + harness + body, encoding="utf-8-sig")
    env = os.environ | {"TEST_STAGE": str(stage), "TEST_TARGET": str(target), "TEST_FAILURE": failure}
    subprocess.run(
        [
            *commands[0][:1],
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script),
            "99999999",
            str(stage),
            str(target),
            str(stage.parent.parent),
        ],
        env=env,
        timeout=30,
        check=True,
    )
    if failure in ("restore", "remove"):
        backups = list(target.glob(".commander-update-*/backup/commander.exe"))
        assert len(backups) == 1 and backups[0].read_text() == "old"
    else:
        version = "new" if failure == "none" else "old"
        assert (target / "commander.exe").read_text() == version
        assert (target / "_internal" / "version").read_text() == version
        assert not list(target.glob(".commander-update-*"))
