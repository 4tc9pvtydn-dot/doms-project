# RB250 dashboard (native pygame app) - ADS1115 voltage / Blinka gpiod fix regression tests
import os
import re
import subprocess
import sys
import types

import pytest

APP = "/app/rb250_dashboard"
os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
if APP not in sys.path:
    sys.path.insert(0, APP)

HW_MODS = ["board", "busio", "digitalio", "adafruit_ads1x15", "adafruit_ads1x15.ads1115",
           "adafruit_ads1x15.analog_in", "adafruit_max31855", "serial"]

BLINKA_MSG = ("Blinka found installed platform dependencies with unsupported versions. "
              "To install supported versions, run: /home/pi/rb250_dashboard/venv/bin/python -m pip "
              "install 'gpiod>=2.2.2,<3' Then restart the Python process. Set "
              "BLINKA_SKIP_DEPENDENCY_CHECK=1 to bypass (not recommended).")


@pytest.fixture
def clean_mods():
    saved = {k: sys.modules.get(k) for k in HW_MODS + ["sensors"]}
    for k in HW_MODS + ["sensors"]:
        sys.modules.pop(k, None)
    yield
    for k, v in saved.items():
        if v is None:
            sys.modules.pop(k, None)
        else:
            sys.modules[k] = v


def _install_fake_ads(volts):
    board = types.ModuleType("board"); board.SCL = "SCL"; board.SDA = "SDA"
    busio = types.ModuleType("busio"); busio.I2C = lambda scl, sda: ("i2c", scl, sda)
    pkg = types.ModuleType("adafruit_ads1x15"); pkg.__path__ = []
    ads = types.ModuleType("adafruit_ads1x15.ads1115")  # v3 lib: no P0.. attrs

    class ADS1115:
        def __init__(self, i2c):
            self.i2c = i2c
    ads.ADS1115 = ADS1115
    ain = types.ModuleType("adafruit_ads1x15.analog_in")

    class AnalogIn:
        def __init__(self, dev, ch):
            assert isinstance(ch, int), f"expected int channel, got {ch!r}"
            self.ch = ch

        @property
        def voltage(self):
            return volts[self.ch]
    ain.AnalogIn = AnalogIn
    pkg.ads1115 = ads; pkg.analog_in = ain
    sys.modules.update({"board": board, "busio": busio, "adafruit_ads1x15": pkg,
                        "adafruit_ads1x15.ads1115": ads, "adafruit_ads1x15.analog_in": ain})


class _BoardRaises(types.ModuleType):
    pass


class _BlinkaFinder:
    """meta path finder that makes `import board` raise the Blinka RuntimeError"""
    calls = 0

    def find_spec(self, name, path=None, target=None):
        if name == "board":
            _BlinkaFinder.calls += 1
            raise RuntimeError(BLINKA_MSG)
        return None


# ---------- static: requirements / install.sh / sensor-test.sh
class TestPackaging:
    def test_requirements_gpiod_pin_after_blinka(self):
        lines = [l.strip() for l in open(f"{APP}/requirements.txt") if l.strip()]
        assert "gpiod>=2.2.2,<3" in lines
        assert lines.index("gpiod>=2.2.2,<3") > lines.index("adafruit-blinka")

    def test_install_sh_syntax_and_python3_dev(self):
        assert subprocess.run(["bash", "-n", f"{APP}/install.sh"]).returncode == 0
        txt = open(f"{APP}/install.sh").read()
        apt = re.search(r"apt-get install -y(.*?)\n\n", txt, re.S).group(1)
        assert "python3-dev" in apt
        assert "pip\" install -q -r \"$DIR/requirements.txt\"" in txt

    def test_sensor_test_sh_no_error_reprint(self):
        txt = open(f"{APP}/sensor-test.sh").read()
        assert subprocess.run(["bash", "-n", f"{APP}/sensor-test.sh"]).returncode == 0
        assert "errors" not in txt


# ---------- sensors.py with fake hardware
class TestSensorsFakeHW:
    def test_fail_not_truncated_140(self, clean_mods, capsys):
        import sensors
        s = sensors.Sensors()
        s._fail("X", "a" * 500)
        assert len(s.errors["X"]) == 500
        s._fail("X", "b" * 900)
        assert len(s.errors["X"]) == 600

    def test_voltage_and_fuel_v3_lib(self, clean_mods):
        _install_fake_ads({1: 1.28, 2: 2.52})
        import sensors
        s = sensors.Sensors()
        v = s.read_voltage()
        assert v == pytest.approx(12.6, abs=0.01)
        f = s.read_fuel_pct()
        assert f == pytest.approx(85.3, abs=0.5)
        assert "ADS1115" not in s.errors

    def test_telemetry_populates_volt(self, clean_mods, tmp_path, monkeypatch):
        _install_fake_ads({1: 1.28, 2: 2.52})
        import config as cfg
        monkeypatch.setattr(cfg, "RIDES_FILE", str(tmp_path / "rides.json"))
        import telemetry
        monkeypatch.setattr(telemetry, "ODO_PATH", str(tmp_path / "odo.json"))
        import sensors
        t = telemetry.Telemetry(sensors.Sensors())
        t.update(0.05)
        assert t.volt == pytest.approx(12.6, abs=0.01)
        assert t.fuel == pytest.approx(85.3, abs=0.5)

    def test_blinka_runtimeerror_full_msg_and_retry(self, clean_mods, capsys, monkeypatch):
        finder = _BlinkaFinder(); _BlinkaFinder.calls = 0
        sys.meta_path.insert(0, finder)
        try:
            import sensors
            clock = [1000.0]
            monkeypatch.setattr(sensors.time, "monotonic", lambda: clock[0])
            s = sensors.Sensors()
            assert s.read_voltage() is None
            assert s.read_cht() is None
            assert s.errors["ADS1115"] == " ".join(BLINKA_MSG.split())
            assert len(s.errors["ADS1115"]) > 140
            assert "gpiod>=2.2.2,<3" in s.errors["CHT"]
            n = _BlinkaFinder.calls
            # within retry window: no re-import
            clock[0] += 1.0
            assert s.read_voltage() is None
            assert _BlinkaFinder.calls == n
            # after RETRY_SECS: retried
            clock[0] += sensors.RETRY_SECS + 0.1
            assert s.read_voltage() is None
            assert _BlinkaFinder.calls > n
            out = capsys.readouterr().out
            # printed once per sensor despite retries
            assert out.count("[sensors] ADS1115 not available") == 1
            # recovers when hardware becomes available
            sys.meta_path.remove(finder)
            _install_fake_ads({1: 1.28, 2: 2.52})
            clock[0] += sensors.RETRY_SECS + 0.1
            assert s.read_voltage() == pytest.approx(12.6, abs=0.01)
            assert "ADS1115" not in s.errors
        finally:
            if finder in sys.meta_path:
                sys.meta_path.remove(finder)


# ---------- main.App.check_power
class TestCheckPower:
    def test_selftest_ok(self):
        env = dict(os.environ, SDL_VIDEODRIVER="dummy", SDL_AUDIODRIVER="dummy")
        r = subprocess.run([sys.executable, "main.py", "--selftest"], cwd=APP, env=env,
                           capture_output=True, text=True, timeout=110)
        assert "SELFTEST OK" in r.stdout, r.stdout + r.stderr
        assert r.returncode == 0
