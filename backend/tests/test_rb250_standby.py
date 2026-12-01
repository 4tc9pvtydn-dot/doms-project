# RB250 dashboard - ignition-off STANDBY, fast boot and boot-splash regression tests (headless)
import os
import re
import shutil
import subprocess
import sys
import tempfile

import pytest

APP = "/app/rb250_dashboard"
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
if APP not in sys.path:
    sys.path.insert(0, APP)

import pygame  # noqa: E402
import config as cfg  # noqa: E402
import telemetry  # noqa: E402
import main as m  # noqa: E402
import ui  # noqa: E402
from selftest import FakeSensors, _settle  # noqa: E402
from theme import Scaler  # noqa: E402


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(telemetry, "ODO_PATH", str(tmp_path / "odo.json"))
    monkeypatch.setattr(cfg, "RIDES_FILE", str(tmp_path / "rides.json"))
    monkeypatch.setattr(cfg, "STANDBY_MINUTES", 30)
    import types
    monkeypatch.setattr(m, "subprocess", types.SimpleNamespace(
        run=lambda *a, **k: pytest.fail(f"real subprocess {a}")))
    yield


def _app(fs):
    app = m.App(fs)
    app.boot_start = 0
    _settle(app)
    return app


def _go_standby(app, fs, t0=100.0):
    fs.v["volt"] = 0.4
    _settle(app, 1.0)
    app.check_power(t0)
    assert app.countdown is not None and not app.standby
    app.check_power(t0 + cfg.POWER_OFF_DELAY - 0.5)
    assert not app.standby, "standby too early"
    app.check_power(t0 + cfg.POWER_OFF_DELAY + 0.1)
    return t0 + cfg.POWER_OFF_DELAY + 0.1


# --- selftest entry point
def test_selftest_ok():
    r = subprocess.run([sys.executable, "main.py", "--selftest"], cwd=APP,
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    assert "SELFTEST OK" in r.stdout


# --- ignition off -> standby, paused, saved
def test_ignition_off_enters_standby(monkeypatch):
    fs = FakeSensors()
    app = _app(fs)
    saves = []
    orig = app.telemetry.save
    monkeypatch.setattr(app.telemetry, "save", lambda: saves.append(1) or orig())
    _go_standby(app, fs)
    assert app.standby and not app.powering_down and not app.halted
    assert app.telemetry.paused is True
    assert app.countdown is None
    assert saves, "telemetry.save not called on standby"
    assert os.path.exists(telemetry.ODO_PATH)
    trip, odo = app.telemetry.trip, app.telemetry.odo
    secs = app.telemetry.rides.__dict__.copy()
    _settle(app, 3.0)  # speed still 42 from fake GPS
    assert app.telemetry.trip == trip and app.telemetry.odo == odo
    assert app.telemetry.rides.__dict__.keys() == secs.keys()


# --- instant resume
def test_wake_from_standby():
    fs = FakeSensors()
    app = _app(fs)
    app.page = m.SETTINGS
    t = _go_standby(app, fs)
    fs.v["volt"] = 13.2
    _settle(app, 1.0)
    app.check_power(t + 60)
    assert not app.standby and not app.powering_down
    assert app.page == m.RIDE and app.telemetry.paused is False
    trip = app.telemetry.trip
    _settle(app, 1.0)
    assert app.telemetry.trip > trip, "miles should count again after wake"


# --- timeout -> poweroff; ignition on during goodbye cancels
def test_standby_timeout_and_cancel():
    fs = FakeSensors()
    app = _app(fs)
    t = _go_standby(app, fs)
    app.check_power(t + 30 * 60 - 1)
    assert app.standby and not app.powering_down
    app.check_power(t + 30 * 60 + 0.01)
    assert app.powering_down and not app.standby
    assert app.shutdown_reason == "STANDBY TIMEOUT" and app._auto_pd
    assert app.telemetry.paused is False
    fs.v["volt"] = 13.5
    _settle(app, 1.0)
    app.check_power(t + 30 * 60 + 1)
    assert not app.powering_down, "ignition on during goodbye should cancel"


def test_standby_timeout_issues_poweroff(monkeypatch):
    fs = FakeSensors()
    app = _app(fs)
    t = _go_standby(app, fs)
    app.check_power(t + 30 * 60 + 1)
    calls = []

    class R:
        returncode = 0
    monkeypatch.setattr(m.subprocess, "run", lambda cmd, **k: calls.append(cmd) or R())
    pygame.init()
    sc = Scaler(640, 480)
    scr = pygame.Surface((640, 480))
    app.draw(scr, sc, 1000.0)
    app.draw(scr, sc, 1000.0 + m.GOODBYE_SECONDS + 0.1)
    assert app.halted and calls and "poweroff" in " ".join(calls[0])


# --- UPS low in standby
def test_ups_low_in_standby():
    fs = FakeSensors(ups=(4.0, 50.0))
    app = _app(fs)
    t = _go_standby(app, fs)
    app.check_power(t + 60)
    assert app.standby
    fs.v["ups"] = (3.45, 6.0)
    _settle(app, 2.5)
    app.check_power(t + 120)
    assert app.powering_down and app.shutdown_reason == "UPS BATTERY LOW"


# --- buttons ignored + standby rendering at all sizes
@pytest.mark.parametrize("size", [(640, 480), (480, 320), (800, 480)])
def test_buttons_ignored_and_draw(size):
    pygame.init()
    scr = pygame.display.set_mode(size)
    sc = Scaler(*size)
    fs = FakeSensors()
    app = _app(fs)
    app.page = m.CRUISE
    _go_standby(app, fs, t0=m.time.monotonic())
    for ev in ("next", "select", "hold", "next"):
        app.button(ev)
    assert app.standby and app.page == m.CRUISE and not app.confirm
    app.draw(scr, sc, m.time.time())
    ui.standby_screen(scr, sc, 0.0)
    ui.standby_screen(scr, sc, 30 * 60)
    ui.countdown_overlay(scr, sc, 2.4)
    # mostly black screen
    assert scr.get_at((5, 5))[:3] == (0, 0, 0)


# --- STANDBY_MINUTES=0 -> old behaviour
def test_standby_disabled(monkeypatch):
    monkeypatch.setattr(cfg, "STANDBY_MINUTES", 0)
    fs = FakeSensors()
    app = _app(fs)
    _go_standby(app, fs)
    assert app.powering_down and not app.standby
    assert app.shutdown_reason == "IGNITION OFF"


# --- missing voltage never triggers
def test_volt_none_never_triggers():
    fs = FakeSensors(volt=None)
    app = _app(fs)
    for t in range(0, 4000, 5):
        app.check_power(float(t))
    assert app.countdown is None and not app.standby and not app.powering_down


# --- brief dip shorter than POWER_OFF_DELAY ignored
def test_short_dip_ignored():
    fs = FakeSensors()
    app = _app(fs)
    fs.v["volt"] = 0.4
    _settle(app, 1.0)
    app.check_power(10.0)
    app.check_power(12.0)
    fs.v["volt"] = 13.0
    _settle(app, 1.0)
    app.check_power(12.5)
    assert app.countdown is None and not app.standby
    fs.v["volt"] = 0.4
    _settle(app, 1.0)
    app.check_power(13.0)
    app.check_power(14.0)
    assert not app.standby, "dip timer should restart after recovery"


# --- main loop low CPU tick in standby
def test_main_loop_tick():
    src = open(os.path.join(APP, "main.py")).read()
    assert re.search(r"clock\.tick\(4 if app\.standby else cfg\.FPS\)", src)
    assert "app.check_power(time.monotonic())" in src


# --- systemd unit content
def test_service_unit():
    s = open(os.path.join(APP, "rb250-dashboard.service")).read()
    for line in ["DefaultDependencies=no", "Conflicts=shutdown.target", "Before=shutdown.target",
                 "StartLimitIntervalSec=0", "ExecStartPre=-+/usr/bin/plymouth quit --retain-splash"]:
        assert line in s, line
    assert re.search(r"^After=.*local-fs\.target", s, re.M)
    unit = s.split("[Service]")[0]
    assert "StartLimitIntervalSec" in unit, "StartLimitIntervalSec must be in [Unit]"


@pytest.mark.skipif(not shutil.which("systemd-analyze"), reason="no systemd-analyze")
def test_service_verify(tmp_path):
    d = tmp_path
    (d / "venv" / "bin").mkdir(parents=True)
    os.symlink(sys.executable, d / "venv" / "bin" / "python")
    (d / "main.py").write_text("")
    s = open(os.path.join(APP, "rb250-dashboard.service")).read()
    s = s.replace("__DIR__", str(d)).replace("__USER__", "root")
    p = d / "rb250-dashboard.service"
    p.write_text(s)
    r = subprocess.run(["systemd-analyze", "verify", str(p)], capture_output=True, text=True)
    assert r.returncode == 0 and "rb250" not in r.stderr, r.stderr


# --- shell scripts: syntax + fast-boot logic on temp copies (sudo/systemctl stubbed)
@pytest.mark.parametrize("f", ["fast-boot.sh", "setup-boot-splash.sh", "install.sh"])
def test_bash_syntax(f):
    assert subprocess.run(["bash", "-n", os.path.join(APP, f)]).returncode == 0


def _run_fastboot(boot, stub, log):
    src = open(os.path.join(APP, "fast-boot.sh")).read()
    src = src.replace("BOOT=/boot/firmware; [ -d \"$BOOT\" ] || BOOT=/boot", f"BOOT={boot}")
    src = src.replace("/etc/cloud", str(boot / "etc_cloud"))
    script = boot / "fb.sh"
    script.write_text(src)
    env = dict(os.environ, PATH=f"{stub}:{os.environ['PATH']}", STUBLOG=str(log))
    return subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env)


def test_fastboot_on_temp_copy(tmp_path):
    boot = tmp_path / "boot"; boot.mkdir()
    (boot / "etc_cloud").mkdir()
    (boot / "config.txt").write_text("dtparam=audio=on\nboot_delay=1\n[all]\n")
    orig_cmd = "console=serial0,115200 console=tty1 root=PARTUUID=abc rootfstype=ext4 fsck.repair=yes rootwait\n"
    (boot / "cmdline.txt").write_text(orig_cmd)
    stub = tmp_path / "stub"; stub.mkdir()
    log = tmp_path / "log"
    (stub / "sudo").write_text('#!/bin/bash\n"$@"\n')
    (stub / "systemctl").write_text('#!/bin/bash\necho "systemctl $*" >> "$STUBLOG"\n')
    (stub / "systemd-analyze").write_text('#!/bin/bash\nexit 0\n')
    for f in stub.iterdir():
        f.chmod(0o755)
    for _ in range(2):  # idempotent
        r = _run_fastboot(boot, stub, log)
        assert r.returncode == 0, r.stderr
    c = (boot / "config.txt").read_text()
    for line in ("disable_splash=1", "boot_delay=0", "initial_turbo=30"):
        assert c.count(line) == 1, (line, c)
    assert "boot_delay=1" not in c
    cmd = (boot / "cmdline.txt").read_text()
    assert cmd.count("\n") == 1, "cmdline must stay one line"
    for p in ("quiet", "loglevel=3", "logo.nologo"):
        assert cmd.split().count(p) == 1, cmd
    assert (boot / "etc_cloud" / "cloud-init.disabled").exists()
    disabled = log.read_text()
    for u in ("ModemManager", "triggerhappy", "cups.service", "apt-daily.timer",
              "man-db.timer", "bluetooth", "NetworkManager-wait-online"):
        assert u in disabled
    for keep in ("ssh", "NetworkManager.service", "getty", "wpa_supplicant", "rb250"):
        assert f"disable --now {keep}" not in disabled, keep
    # backup should hold the ORIGINAL cmdline (so undo works after a re-run)
    bak = (boot / "cmdline.txt.bak").read_text()
    assert bak == orig_cmd, f"backup overwritten on second run: {bak!r}"
