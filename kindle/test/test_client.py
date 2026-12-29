#!/usr/bin/env python3
"""Tests for the Kindle client scripts, run on a computer.

    python3 kindle/test/test_client.py

1. The UK-time and schedule maths in lib.sh are checked against Python's
   zoneinfo for thousands of timestamps, including every clock change.
2. The clock helpers (digits drawn, wake-ups each minute) at chosen times.
3. The real scripts are driven through sleep, timer wake, a failed fetch and
   waking to read, with fake versions of the Kindle's lipc tools, curl and
   FBInk, with the clock off and on.

Scripts run under BusyBox ash (the Kindle's shell) when a busybox binary is
on PATH or in $BUSYBOX, and always under /bin/sh.
"""

import os
import random
import shutil
import subprocess
import tempfile
import textwrap
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
CLIENT = HERE.parent
BIN = CLIENT / "dashboard" / "bin"
CLOCK_DIR = CLIENT / "dashboard" / "clock"
LONDON = ZoneInfo("Europe/London")
SCHEDULE = [("06:00", "10:00", 10), ("10:00", "22:00", 30), ("22:00", "06:00", 120)]
TOKEN = "secret123abc"
FIXTURE_PNG = CLIENT.parent / "worker" / "preview" / "normal.png"


def find_busybox():
    path = os.environ.get("BUSYBOX") or shutil.which("busybox")
    return path if path and os.access(path, os.X_OK) else None


SHELLS = [("sh", ["/bin/sh"])]
if find_busybox():
    SHELLS.insert(0, ("busybox", [find_busybox(), "ash"]))


# ---------------------------------------------------------------- reference


def minutes(hhmm):
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def is_slot(mod):
    for start, end, iv in SCHEDULE:
        s, e = minutes(start), minutes(end)
        off = (mod - s) % 1440
        length = (e - s) % 1440 or 1440
        if off < length:
            return off % iv == 0
    return False


def ref_next_slot(now):
    t = (now + 119) // 60 * 60
    for _ in range(1440):
        local = datetime.fromtimestamp(t, LONDON)
        if is_slot(local.hour * 60 + local.minute):
            return t, local.strftime("%H:%M")
        t += 60
    raise AssertionError("no slot")


def clock_changes(year_from, year_to):
    """UTC instants where Europe/London changes offset."""
    out = []
    t = datetime(year_from, 1, 1, tzinfo=timezone.utc)
    end = datetime(year_to, 12, 31, tzinfo=timezone.utc)
    prev = t.astimezone(LONDON).utcoffset()
    while t < end:
        t += timedelta(hours=1)
        off = t.astimezone(LONDON).utcoffset()
        if off != prev:
            out.append(int(t.timestamp()))
            prev = off
    return out


class TimeMaths(unittest.TestCase):
    """lib.sh's London time and next refresh, against zoneinfo."""

    @classmethod
    def setUpClass(cls):
        rng = random.Random(42)
        lo = int(datetime(2025, 1, 1, tzinfo=timezone.utc).timestamp())
        hi = int(datetime(2037, 12, 31, tzinfo=timezone.utc).timestamp())
        epochs = [rng.randrange(lo, hi) for _ in range(1500)]
        for change in clock_changes(2025, 2037):
            for delta in (-7260, -3601, -3600, -61, -1, 0, 1, 59, 60, 3599, 3600, 7200):
                epochs.append(change + delta)
        cls.epochs = epochs

    def run_driver(self, shell):
        driver = textwrap.dedent(
            f"""
            DASH_RUN=/nonexistent
            . "{BIN}/lib.sh"
            SCHEDULE="06:00-10:00=10 10:00-22:00=30 22:00-06:00=120"
            while read -r t; do
                london "$t"
                parts="$L_Y $L_M $L_D $L_H $L_MI $L_S"
                next_slot "$t"
                echo "$t $parts $NEXT_EPOCH $NEXT_HHMM"
            done
            """
        )
        with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False) as f:
            f.write(driver)
        try:
            out = subprocess.run(
                shell + [f.name],
                input="\n".join(map(str, self.epochs)) + "\n",
                capture_output=True,
                text=True,
                check=True,
                timeout=600,
            ).stdout
        finally:
            os.unlink(f.name)
        return out.strip().splitlines()

    def test_against_zoneinfo(self):
        for name, shell in SHELLS:
            with self.subTest(shell=name):
                lines = self.run_driver(shell)
                self.assertEqual(len(lines), len(self.epochs))
                for line in lines:
                    t, y, mo, d, h, mi, s, nxt, nxt_hhmm = line.split()
                    local = datetime.fromtimestamp(int(t), LONDON)
                    self.assertEqual(
                        (int(y), int(mo), int(d), int(h), int(mi), int(s)),
                        (local.year, local.month, local.day, local.hour, local.minute, local.second),
                        f"london({t})",
                    )
                    self.assertEqual((int(nxt), nxt_hhmm), ref_next_slot(int(t)), f"next_slot({t})")

    def test_known_points(self):
        # 06:44 BST on Fri 9 Oct 2026 -> next refresh 06:50.
        t = int(datetime(2026, 10, 9, 5, 44, tzinfo=timezone.utc).timestamp())
        self.assertEqual(ref_next_slot(t)[1], "06:50")
        # 10:05 -> 10:30; 21:59:30 -> 22:00 is less than a minute away -> 00:00.
        t = int(datetime(2026, 10, 9, 9, 5, tzinfo=timezone.utc).timestamp())
        self.assertEqual(ref_next_slot(t)[1], "10:30")
        t = int(datetime(2026, 10, 9, 20, 59, 30, tzinfo=timezone.utc).timestamp())
        self.assertEqual(ref_next_slot(t)[1], "00:00")


# ---------------------------------------------------------------- simulation

FAKE_GET = """#!/bin/sh
[ "$1" = -i ] || [ "$1" = -s ] && shift
f="$FAKE/props/$1.$2"
[ -f "$f" ] && cat "$f" && exit 0
exit 1
"""

FAKE_SET = """#!/bin/sh
[ "$1" = -i ] || [ "$1" = -s ] && shift
echo "set $1 $2 $3" >> "$FAKE/calls.log"
printf '%s' "$3" > "$FAKE/props/$1.$2"
state=$(cat "$FAKE/props/com.lab126.powerd.state" 2>/dev/null)
# With "wifi_stuck", Wi-Fi won't connect until the Wi-Fi service is restarted;
# with "wifi_stuck_asleep" as well, only a restart while awake clears it.
if [ "$1.$2.$3" = com.lab126.wifid.enable.0 ]; then
    if [ ! -f "$FAKE/wifi_stuck_asleep" ] || [ "$state" = active ]; then rm -f "$FAKE/wifi_stuck"; fi
fi
if [ "$1.$2" = com.lab126.cmd.wirelessEnable ]; then
    if [ "$3" = 1 ] && [ ! -f "$FAKE/wifi_stuck" ]; then echo CONNECTED; else echo NA; fi > "$FAKE/props/com.lab126.wifid.cmState"
fi
# Waking and the power button change the power state and send its event.
if [ "$1.$2" = com.lab126.powerd.wakeUp ] && [ "$state" != active ]; then
    printf active > "$FAKE/props/com.lab126.powerd.state"
    echo "outOfScreenSaver 1" > "$FAKE/events.fifo"
elif [ "$1.$2" = com.lab126.powerd.powerButton ] && [ "$state" = active ]; then
    printf screenSaver > "$FAKE/props/com.lab126.powerd.state"
    echo "goingToScreenSaver 1" > "$FAKE/events.fifo"
fi
"""

FAKE_WAIT = """#!/bin/sh
exec cat "$FAKE/events.fifo"
"""

FAKE_CURL = """#!/bin/sh
[ "$1" = -V ] && echo "curl 8.22.0 (fake)" && exit 0
echo "$WHICH_CURL" >> "$FAKE/which.log"
out=""; url=""
while [ $# -gt 0 ]; do
    case "$1" in
        -o) out=$2; shift ;;
        --connect-timeout|--max-time|--retry|--cacert) shift ;;
        -*) ;;
        *) url=$1 ;;
    esac
    shift
done
echo "$url" >> "$FAKE/urls.log"
echo "curl" >> "$FAKE/calls.log"
[ -f "$FAKE/curl_delay" ] && sleep "$(cat "$FAKE/curl_delay")"
if [ -f "$FAKE/curl_no_network" ]; then
    echo "curl: (7) Failed to connect" >&2
    exit 7
fi
if [ -f "$FAKE/curl_fail" ]; then
    echo "curl: (22) The requested URL returned error: 503 for $url" >&2
    exit 22
fi
cp "$FAKE/fixture.png" "$out"
"""

FAKE_FBINK = """#!/bin/sh
for a in "$@"; do
    case "$a" in file=*) spec=${a#file=} ;; esac
done
img=${spec%%,*}
case "$img" in
    */clock/[0-9].png)
        d=${img##*/}
        x=${spec#*,x=}
        echo "digit ${d%.png} x=${x%%,*}" >> "$FAKE/calls.log"
        ;;
    */clock/*.png)
        d=${img##*/}
        x=${spec#*,x=}
        echo "paste ${d%.png} x=${x%%,*} y=${spec##*,y=}" >> "$FAKE/calls.log"
        ;;
    *) echo "draw $(md5sum "$img" | cut -c1-8)" >> "$FAKE/calls.log" ;;
esac
"""


def clock_values():
    text = (CLOCK_DIR / "clock.sh").read_text()
    return dict(part.split("=") for line in text.splitlines() if line and not line.startswith("#") for part in line.split())


def clock_positions():
    values = clock_values()
    return [values[f"CLOCK_X{i}"] for i in range(1, 5)]


def offline_pastes(hhmm):
    """What draw_offline pastes for "OFFLINE SINCE hh:mm", as the fake FBInk logs it."""
    v = clock_values()
    digits = hhmm.replace(":", "")
    cells = [f"paste offline{d} x={v[f'OFFLINE_X{i + 1}']} y={v['OFFLINE_Y']}" for i, d in enumerate(digits)]
    return [f"paste offline x={v['OFFLINE_X']} y={v['OFFLINE_Y']}"] + cells


def epoch(y, mo, d, h, mi, s=0):
    return int(datetime(y, mo, d, h, mi, s, tzinfo=LONDON).timestamp())


class ClockFunctions(unittest.TestCase):
    """lib.sh's clock helpers at chosen times, with fake FBInk and lipc."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kdash-clock-"))
        self.run_dir = self.tmp / "run"
        self.fake = self.tmp / "fake"
        self.fakebin = self.tmp / "fakebin"
        for d in (self.run_dir, self.fake / "props", self.fakebin):
            d.mkdir(parents=True)
        shutil.copytree(CLOCK_DIR, self.run_dir / "clock")
        (self.run_dir / "config.sh").write_text('CLOCK_OFF=""\n')  # on all night, unless a test says otherwise
        for name, body in (("lipc-set-prop", FAKE_SET), ("fbink", FAKE_FBINK)):
            p = self.fakebin / name
            p.write_text(body)
            p.chmod(0o755)
        self.xs = clock_positions()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_at(self, now, script, shell):
        driver = f"""
            . "{BIN}/lib.sh"
            load_config
            date() {{ echo "$NOW"; }}
            {script}
        """
        env = {
            **os.environ,
            "PATH": f"{self.fakebin}:{os.environ['PATH']}",
            "FAKE": str(self.fake),
            "DASH_RUN": str(self.run_dir),
            "FBINK": str(self.fakebin / "fbink"),
            "NOW": str(now),
        }
        (self.fake / "calls.log").write_text("")
        out = subprocess.run(shell + ["-c", textwrap.dedent(driver)], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return (self.fake / "calls.log").read_text().splitlines()

    def shown(self):
        return (self.run_dir / "clock_shown").read_text().split()

    def log(self):
        p = self.run_dir / "log.txt"
        return p.read_text() if p.exists() else ""

    def test_draws_only_changed_digits(self):
        x1, x2, x3, x4 = self.xs
        for name, shell in SHELLS:
            with self.subTest(shell=name):
                # Nothing while our dashboard isn't showing.
                (self.run_dir / "clock_shown").unlink(missing_ok=True)
                self.assertEqual(self.run_at(epoch(2026, 10, 9, 6, 44), "draw_clock", shell), [])
                # Just after the full image: every digit.
                (self.run_dir / "clock_shown").write_text("- - - -\n")
                calls = self.run_at(epoch(2026, 10, 9, 6, 44, 3), "draw_clock", shell)
                self.assertEqual(calls, [f"digit 0 x={x1}", f"digit 6 x={x2}", f"digit 4 x={x3}", f"digit 4 x={x4}"])
                self.assertEqual(self.shown(), ["0", "6", "4", "4"])
                # Same minute: nothing. Next minute: one digit.
                self.assertEqual(self.run_at(epoch(2026, 10, 9, 6, 44, 40), "draw_clock", shell), [])
                self.assertEqual(self.run_at(epoch(2026, 10, 9, 6, 45, 2), "draw_clock", shell), [f"digit 5 x={x4}"])
                # 06:59 -> 07:00: three digits. 23:59 -> 00:00 (GMT, after the clocks go back): all four.
                (self.run_dir / "clock_shown").write_text("0 6 5 9\n")
                calls = self.run_at(epoch(2026, 10, 9, 7, 0, 1), "draw_clock", shell)
                self.assertEqual(calls, [f"digit 7 x={x2}", f"digit 0 x={x3}", f"digit 0 x={x4}"])
                (self.run_dir / "clock_shown").write_text("2 3 5 9\n")
                calls = self.run_at(epoch(2026, 11, 2, 0, 0, 1), "draw_clock", shell)
                self.assertEqual(calls, [f"digit 0 x={x1}", f"digit 0 x={x2}", f"digit 0 x={x3}", f"digit 0 x={x4}"])

    def test_wakes_each_minute(self):
        x4 = self.xs[3]
        for name, shell in SHELLS:
            with self.subTest(shell=name):
                (self.run_dir / "clock_shown").write_text("0 6 4 4\n")
                (self.run_dir / "log.txt").unlink(missing_ok=True)
                (self.run_dir / "next_epoch").write_text(str(epoch(2026, 10, 9, 6, 50)))
                # Mid-minute: wake at the next minute, quietly.
                calls = self.run_at(epoch(2026, 10, 9, 6, 44, 20), "set_wake_timer", shell)
                self.assertEqual(calls, ["set com.lab126.powerd rtcWakeup 40"])
                self.assertEqual(self.log(), "")
                # Too close to the next minute: show it now, wake for the one after.
                calls = self.run_at(epoch(2026, 10, 9, 6, 44, 50), "set_wake_timer", shell)
                self.assertEqual(calls, [f"digit 5 x={x4}", "set com.lab126.powerd rtcWakeup 70"])
                # The refresh comes at the next minute: wake for it, logged.
                calls = self.run_at(epoch(2026, 10, 9, 6, 49, 20), "set_wake_timer", shell)
                self.assertEqual(calls, ["set com.lab126.powerd rtcWakeup 40"])
                self.assertIn("wake timer set for 06:50 (40s)", self.log())
                # A refresh moments away is kept, not skipped.
                calls = self.run_at(epoch(2026, 10, 9, 6, 49, 50), "set_wake_timer", shell)
                self.assertEqual(calls[-1], "set com.lab126.powerd rtcWakeup 20")
                self.assertEqual((self.run_dir / "next_epoch").read_text().strip(), str(epoch(2026, 10, 9, 6, 50)))
                # So is one that has just passed: the Kindle repeats readyToSuspend
                # every few seconds, and one can come just after the refresh time.
                for late in (0, 4):
                    calls = self.run_at(epoch(2026, 10, 9, 6, 50, late), "set_wake_timer", shell)
                    self.assertEqual(calls, ["set com.lab126.powerd rtcWakeup 20"])
                    self.assertEqual((self.run_dir / "next_epoch").read_text().strip(), str(epoch(2026, 10, 9, 6, 50)))
                # Clock off: as before, only refreshes, at least a minute away...
                (self.run_dir / "config.sh").write_text('CLOCK=0\n')
                calls = self.run_at(epoch(2026, 10, 9, 6, 44, 20), "set_wake_timer", shell)
                self.assertEqual(calls, ["set com.lab126.powerd rtcWakeup 340"])
                # ...and one moments away or just passed is kept, a minute late.
                for t in (epoch(2026, 10, 9, 6, 49, 50), epoch(2026, 10, 9, 6, 50, 5)):
                    calls = self.run_at(t, "set_wake_timer", shell)
                    self.assertEqual(calls, ["set com.lab126.powerd rtcWakeup 60"])
                    self.assertEqual((self.run_dir / "next_epoch").read_text().strip(), str(epoch(2026, 10, 9, 6, 50)))
                (self.run_dir / "config.sh").write_text("")

    def test_quiet_hours_default(self):
        script = 'in_hours "$WAKE_QUIET" "$NOW" && echo "$HOURS_LEFT" > "$DASH_RUN/out" || echo no > "$DASH_RUN/out"'
        for name, shell in SHELLS:
            with self.subTest(shell=name):
                # Winter and summer: 22:00 to 07:00, UK time.
                for mo in (1, 7):
                    for h, mi, expected in ((21, 59, "no"), (22, 0, "540"), (0, 0, "420"), (6, 59, "1"), (7, 0, "no"), (12, 0, "no")):
                        self.run_at(epoch(2027, mo, 5, h, mi), script, shell)
                        self.assertEqual((self.run_dir / "out").read_text().strip(), expected, (mo, h, mi))

    def test_offline_note(self):
        for name, shell in SHELLS:
            with self.subTest(shell=name):
                # Nothing while updates work.
                (self.run_dir / "offline_since").unlink(missing_ok=True)
                self.assertEqual(self.run_at(epoch(2026, 10, 13, 9, 0), "draw_offline", shell), [])
                # Failing since 07:30:11: the note, then its four digits.
                (self.run_dir / "offline_since").write_text(str(epoch(2026, 10, 13, 7, 30, 11)))
                calls = self.run_at(epoch(2026, 10, 13, 9, 0), "draw_offline", shell)
                self.assertEqual(calls, offline_pastes("07:30"))

    def test_refreshes_at_midnight(self):
        # So the date changes with the clock, even if the schedule skips midnight.
        script = 'SCHEDULE="06:00-22:00=30 22:00-06:00=180"; CLOCK=$C; next_slot "$NOW"; echo "$NEXT_HHMM" > "$DASH_RUN/out"'
        for name, shell in SHELLS:
            with self.subTest(shell=name):
                for clock, expected in (("1", "00:00"), ("0", "01:00")):
                    self.run_at(epoch(2026, 10, 9, 23, 30), script.replace("$C", clock), shell)
                    self.assertEqual((self.run_dir / "out").read_text().strip(), expected, f"CLOCK={clock}")

    def test_off_overnight(self):
        x1, x2, x3, x4 = self.xs
        v = clock_values()
        no_clock = f"paste noclock x={v['NOCLOCK_X']} y={v['NOCLOCK_Y']}"
        no_time = f"paste notime x={v['NOTIME_X']} y={v['NOTIME_Y']}"
        (self.run_dir / "dashboard.png").write_bytes(b"image")
        config = ""  # the defaults: off from 23:00 to 06:00
        (self.run_dir / "config.sh").write_text(config)
        wake = "set com.lab126.powerd rtcWakeup"
        for name, shell in SHELLS:
            with self.subTest(shell=name):
                (self.run_dir / "log.txt").unlink(missing_ok=True)
                (self.run_dir / "offline_since").unlink(missing_ok=True)
                shown = self.run_dir / "clock_shown"
                shown.write_text("2 2 5 9\n")
                (self.run_dir / "next_epoch").write_text(str(epoch(2026, 12, 30, 0, 0)))
                # 22:59: still on, and wakes at 23:00 to take it away.
                self.assertEqual(self.run_at(epoch(2026, 12, 29, 22, 59, 5), "draw_clock; set_wake_timer", shell), [f"{wake} 55"])
                # 23:00: gone, with its label. Then no wake until the refresh at midnight.
                calls = self.run_at(epoch(2026, 12, 29, 23, 0, 0), "draw_clock; draw_clock; set_wake_timer", shell)
                self.assertEqual(calls, [no_clock, no_time, f"{wake} 3600"])
                self.assertEqual(self.shown(), ["off"])
                self.assertIn("clock: off until 06:00", self.log())
                # Moments before 23:00: taken away early, like the digits.
                shown.write_text("2 2 5 9\n")
                calls = self.run_at(epoch(2026, 12, 29, 22, 59, 50), "set_wake_timer", shell)
                self.assertEqual(calls, [no_clock, no_time, f"{wake} 3610"])
                # A refresh in the night draws the new image, without its time.
                (self.run_dir / "next_epoch").write_text(str(epoch(2026, 12, 30, 4, 0)))
                calls = self.run_at(epoch(2026, 12, 30, 2, 0, 12), "show_dashboard; set_wake_timer", shell)
                self.assertRegex(calls[0], "^draw ")
                self.assertEqual(calls[1:], [no_clock, no_time, f"{wake} 7188"])
                # With updates failing, the offline note stays in the label's place.
                (self.run_dir / "offline_since").write_text(str(epoch(2026, 12, 30, 2, 0)))
                calls = self.run_at(epoch(2026, 12, 30, 2, 1), "show_dashboard", shell)
                self.assertEqual(calls[1:], offline_pastes("02:00") + [no_clock])
                (self.run_dir / "offline_since").unlink()
                # It comes back at 06:00 even if no refresh is due then.
                (self.run_dir / "next_epoch").write_text(str(epoch(2026, 12, 30, 7, 0)))
                self.assertEqual(self.run_at(epoch(2026, 12, 30, 5, 30), "set_wake_timer", shell), [f"{wake} 1800"])
                self.assertEqual(self.run_at(epoch(2026, 12, 30, 5, 59, 30), "draw_clock", shell), [])
                calls = self.run_at(epoch(2026, 12, 30, 6, 0, 1), "draw_clock", shell)
                self.assertRegex(calls[0], "^draw ")
                self.assertEqual(calls[1:], [f"digit 0 x={x1}", f"digit 6 x={x2}", f"digit 0 x={x3}", f"digit 0 x={x4}"])
                self.assertEqual(self.shown(), ["0", "6", "0", "0"])
                # Switched off (or not understood): on all night, as before.
                for value in ("", "never", "23:00", "23:00-6am"):
                    (self.run_dir / "config.sh").write_text(config + f'CLOCK_OFF="{value}"\n')
                    shown.write_text("0 1 5 9\n")
                    calls = self.run_at(epoch(2026, 12, 30, 2, 0, 5), "draw_clock; set_wake_timer", shell)
                    self.assertEqual(calls[-1], f"{wake} 55", value)
                    self.assertEqual(self.shown(), ["0", "2", "0", "0"], value)
                # Hours that don't cross midnight work too.
                (self.run_dir / "config.sh").write_text(config + 'CLOCK_OFF="1:00-5:30"\n')
                script = 'clock_hidden "$NOW" && echo "$HIDDEN_MINS" > "$DASH_RUN/out" || echo no > "$DASH_RUN/out"'
                for h, mi, expected in ((0, 59, "no"), (1, 0, "270"), (5, 29, "1"), (5, 30, "no"), (23, 30, "no")):
                    self.run_at(epoch(2026, 12, 30, h, mi), script, shell)
                    self.assertEqual((self.run_dir / "out").read_text().strip(), expected, (h, mi))
                (self.run_dir / "config.sh").write_text(config)

BUSYBOX_APPLETS = "cat cp cut date dd head mkdir mv rm rmdir sed setsid sleep tail tr wc md5sum".split()


class Simulation(unittest.TestCase):
    """The real scripts against a fake Kindle."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="kdash-"))
        self.home = self.tmp / "us" / "dashboard"
        self.run_dir = self.tmp / "run"
        self.fake = self.tmp / "fake"
        self.fakebin = self.tmp / "fakebin"
        for d in (self.home, self.fake / "props", self.fakebin):
            d.mkdir(parents=True)
        shutil.copytree(BIN, self.home / "bin")
        (self.home / "certs").mkdir()
        (self.home / "certs" / "cacert.pem").write_text("dummy")
        (self.home / "config.sh").write_text(
            f'DASHBOARD_URL="https://example.test/"\r\nDASHBOARD_TOKEN="{TOKEN}"\r\n'
            "DRAW_DELAY=0\r\nWIFI_TIMEOUT=5\r\nFETCH_TIMEOUT=10\r\nCLOCK=0\r\n"
        )
        shutil.copytree(CLOCK_DIR, self.home / "clock")
        shutil.copy(FIXTURE_PNG, self.fake / "fixture.png")
        self.props(
            {
                "com.lab126.powerd.state": "active",
                "com.lab126.powerd.battLevel": "80",
                "com.lab126.cmd.wirelessEnable": "0",
                "com.lab126.wifid.cmState": "NA",
                "com.lab126.volumd.userstoreIsAvailable": "1",
            }
        )
        for name, body in (
            ("lipc-get-prop", FAKE_GET),
            ("lipc-set-prop", FAKE_SET),
            ("lipc-wait-event", FAKE_WAIT),
            ("curl", FAKE_CURL.replace("$WHICH_CURL", "system")),
            ("fbink", FAKE_FBINK),
        ):
            p = self.fakebin / name
            p.write_text(body)
            p.chmod(0o755)
        # Stand-in for the bundled ARM curl.
        (self.home / "bin" / "curl").write_text(FAKE_CURL.replace("$WHICH_CURL", "bundled"))
        os.mkfifo(self.fake / "events.fifo")
        self.fifo = os.open(self.fake / "events.fifo", os.O_RDWR)

    def tearDown(self):
        try:
            self.ctl("stop")
        finally:
            os.close(self.fifo)
            if os.environ.get("KDASH_KEEP"):
                print(f"\nkept {self.tmp}")
            else:
                shutil.rmtree(self.tmp, ignore_errors=True)

    # helpers

    def use_shell(self, name, shell):
        if name == "busybox":
            sh = self.fakebin / "sh"
            sh.write_text(f'#!/bin/sh\nexec "{shell[0]}" ash "$@"\n')
            sh.chmod(0o755)
            for applet in BUSYBOX_APPLETS:
                link = self.fakebin / applet
                if not link.exists():
                    link.symlink_to(shell[0])

    def env(self):
        return {
            **os.environ,
            "PATH": f"{self.fakebin}:{os.environ['PATH']}",
            "FAKE": str(self.fake),
            "DASH_HOME": str(self.home),
            "DASH_RUN": str(self.run_dir),
            "FBINK": str(self.fakebin / "fbink"),
        }

    def ctl(self, cmd):
        sh = str(self.fakebin / "sh") if (self.fakebin / "sh").exists() else "/bin/sh"
        return subprocess.run(
            [sh, str(self.home / "bin" / "ctl.sh"), cmd], env=self.env(), capture_output=True, text=True, timeout=60
        )

    def props(self, values):
        for k, v in values.items():
            (self.fake / "props" / k).write_text(v)

    def event(self, line):
        os.write(self.fifo, (line + "\n").encode())

    def calls(self):
        p = self.fake / "calls.log"
        return p.read_text().splitlines() if p.exists() else []

    def clear_calls(self):
        (self.fake / "calls.log").write_text("")

    def wait_for(self, predicate, timeout=15, what="condition"):
        end = time.time() + timeout
        while time.time() < end:
            if predicate():
                return
            time.sleep(0.1)
        self.fail(f"timed out waiting for {what}; calls: {self.calls()}; log: {self.log_text()}")

    def update_idle(self):
        return not (self.run_dir / "lock").exists() and not (self.run_dir / "pending").exists()

    def log_text(self):
        text = ""
        for p in (self.home / "log.txt", self.run_dir / "log.txt"):
            if p.exists():
                text += p.read_text()
        return text

    # the scenario

    def test_sleep_wake_cycle(self):
        for name, shell in SHELLS:
            with self.subTest(shell=name):
                if name != SHELLS[0][0]:
                    self.tearDown()
                    self.setUp()
                self.use_shell(name, shell)
                self.scenario()

    def scenario(self):
        # Start while awake with Wi-Fi off: fetch once, then Wi-Fi back off.
        out = self.ctl("start")
        self.assertIn("Dashboard started.", out.stdout, out.stderr)
        self.wait_for(lambda: "curl" in self.calls() and self.update_idle(), what="first fetch")
        calls = self.calls()
        self.assertEqual(calls[0], "set com.lab126.cmd wirelessEnable 1")
        self.assertEqual(calls[-1], "set com.lab126.cmd wirelessEnable 0")
        self.assertFalse(any(c.startswith("draw") for c in calls), "must not draw while awake")
        url = (self.fake / "urls.log").read_text().splitlines()[-1]
        self.assertRegex(url, rf"^https://example.test/\?k={TOKEN}&batt=80&next=\d\d:\d\d$")
        self.assertTrue((self.home / "cache" / "dashboard.png").exists())
        self.assertIn("OK at", (self.run_dir / "last_result").read_text())
        self.assertEqual(set((self.fake / "which.log").read_text().split()), {"bundled"})

        # Go to sleep with Wi-Fi on: not due, so draw the cached image and turn Wi-Fi off.
        self.clear_calls()
        self.props({"com.lab126.cmd.wirelessEnable": "1", "com.lab126.powerd.state": "screenSaver"})
        self.event("goingToScreenSaver 1")
        self.wait_for(lambda: any(c.startswith("draw") for c in self.calls()), what="draw on sleep")
        self.assertIn("set com.lab126.cmd wirelessEnable 0", self.calls())
        self.assertNotIn("curl", self.calls())
        self.assertEqual((self.run_dir / "wifi_was").read_text().strip(), "1")

        # A repeated sleep event must not overwrite the remembered setting with our own "off".
        self.event("goingToScreenSaver 1")
        time.sleep(0.5)
        self.assertEqual((self.run_dir / "wifi_was").read_text().strip(), "1")

        # About to suspend: arm the wake timer for the next refresh.
        self.clear_calls()
        self.props({"com.lab126.powerd.state": "readyToSuspend"})
        self.event("readyToSuspend 5")
        self.wait_for(lambda: any("rtcWakeup" in c for c in self.calls()), what="wake timer")
        secs = int([c for c in self.calls() if "rtcWakeup" in c][-1].split()[-1])
        self.assertTrue(60 <= secs <= 7200, secs)

        # Timer wake with a slow download; readyToSuspend arrives mid-fetch.
        self.clear_calls()
        (self.run_dir / "next_epoch").write_text(str(int(time.time())))
        (self.fake / "curl_delay").write_text("3")
        self.props({"com.lab126.powerd.state": "screenSaver"})
        self.event("wakeupFromSuspend 0")
        self.props({"com.lab126.powerd.state": "readyToSuspend"})
        self.event("readyToSuspend 5")
        self.wait_for(lambda: "curl" in self.calls() and self.update_idle(), what="timer refresh")
        calls = self.calls()
        self.assertIn("set com.lab126.powerd deferSuspend 25", calls)  # 5 + 10 + 10
        self.assertEqual(calls[-1], "set com.lab126.powerd deferSuspend 2", calls)
        order = [c for c in calls if "wirelessEnable" in c or c == "curl" or c.startswith("draw")]
        self.assertEqual(order[:2], ["set com.lab126.cmd wirelessEnable 1", "curl"])
        self.assertIn("set com.lab126.cmd wirelessEnable 0", order[2:])
        self.assertTrue(any(c.startswith("draw") for c in order[2:]))
        self.assertTrue(any("rtcWakeup" in c for c in calls))
        (self.fake / "curl_delay").unlink()

        # A failed fetch while asleep keeps (and redraws) the last image.
        self.clear_calls()
        before = (self.run_dir / "dashboard.png").read_bytes()
        (self.fake / "curl_fail").write_text("")
        (self.run_dir / "next_epoch").write_text(str(int(time.time())))
        self.props({"com.lab126.powerd.state": "screenSaver"})
        self.event("wakeupFromSuspend 0")
        self.wait_for(lambda: "curl" in self.calls() and self.update_idle(), what="failed refresh")
        self.assertEqual((self.run_dir / "dashboard.png").read_bytes(), before)
        self.assertTrue(any(c.startswith("draw") for c in self.calls()))
        self.assertIn("FAILED", (self.run_dir / "last_result").read_text())
        (self.fake / "curl_fail").unlink()

        # Power-button wake when no refresh is due: no fetch.
        self.clear_calls()
        self.event("wakeupFromSuspend 0")
        time.sleep(2.5)
        self.assertNotIn("curl", self.calls())

        # Woken to read: Wi-Fi goes back to how it was before sleep (on).
        self.props({"com.lab126.powerd.state": "active"})
        self.event("outOfScreenSaver 1")
        self.wait_for(lambda: "set com.lab126.cmd wirelessEnable 1" in self.calls(), what="Wi-Fi restore")

        # Update Now from the library.
        self.clear_calls()
        out = self.ctl("update")
        self.assertIn("Done.", out.stdout, out.stderr)
        self.assertIn("Background refresh: running", out.stdout)

        # Stop: the whole process group goes.
        pgid = int((self.run_dir / "daemon.pgid").read_text())
        out = self.ctl("stop")
        self.assertIn("Dashboard stopped.", out.stdout)
        time.sleep(0.5)
        with self.assertRaises(ProcessLookupError):
            os.killpg(pgid, 0)

        # The token never reaches the log.
        log = self.log_text()
        self.assertIn("fetch failed (curl exit 22) from example.test:", log)
        self.assertIn("dashboard address: example.test", log)
        self.assertNotIn(TOKEN, log)

    def test_restarts_stuck_wifi(self):
        for name, shell in SHELLS:
            with self.subTest(shell=name):
                if name != SHELLS[0][0]:
                    self.tearDown()
                    self.setUp()
                self.use_shell(name, shell)
                self.stuck_wifi_scenario()

    def stuck_wifi_scenario(self):
        with open(self.home / "config.sh", "a") as f:
            f.write("WAKE_TO_RECONNECT=0\n")
        self.props({"com.lab126.wifid.currentEssid": "HomeNet"})
        self.ctl("start")
        self.wait_for(lambda: "curl" in self.calls() and self.update_idle(), what="first fetch")
        self.assertEqual((self.run_dir / "wifi_network").read_text(), "HomeNet")
        self.props({"com.lab126.powerd.state": "screenSaver"})
        self.event("goingToScreenSaver 1")
        self.wait_for(lambda: any(c.startswith("draw") for c in self.calls()), what="draw on sleep")
        self.assertFalse(any(c.startswith("paste") for c in self.calls()))

        # Timer wake with Wi-Fi stuck: no connection within WIFI_TIMEOUT (5 s),
        # and "OFFLINE SINCE" goes on screen over the redrawn image.
        self.clear_calls()
        (self.fake / "wifi_stuck").write_text("")
        (self.run_dir / "next_epoch").write_text(str(int(time.time())))
        began = time.time()
        self.event("wakeupFromSuspend 0")
        self.wait_for(lambda: "Wi-Fi did not connect" in self.log_text() and self.update_idle(), what="failed update")
        self.assertLess(time.time() - began, 15)
        calls = self.calls()
        self.assertNotIn("curl", calls)
        self.assertNotIn("set com.lab126.wifid enable 0", calls)  # no restart the first time
        since = int((self.run_dir / "offline_since").read_text())
        draw = next(i for i, c in enumerate(calls) if c.startswith("draw"))
        hhmm = datetime.fromtimestamp(since, LONDON).strftime("%H:%M")
        self.assertEqual([c for c in calls[draw + 1 :] if c.startswith("paste")], offline_pastes(hhmm))
        self.assertIn(
            "Wi-Fi did not connect within 5s (cmState NA, wirelessEnable 1, wifid enable ?, wpa_state ?)", self.log_text()
        )

        # The next update restarts Wi-Fi first, which clears it here. The
        # fetched image is drawn without the note.
        self.clear_calls()
        (self.run_dir / "next_epoch").write_text(str(int(time.time())))
        self.event("wakeupFromSuspend 0")
        self.wait_for(lambda: "curl" in self.calls() and self.update_idle(), what="update after restart")
        calls = self.calls()
        self.assertEqual(
            calls[:5],
            [
                "set com.lab126.wifid enable 0",
                "set com.lab126.cmd wirelessEnable 0",
                "set com.lab126.cmd wirelessEnable 1",
                "set com.lab126.wifid enable 1",
                "set com.lab126.cmd ensureConnection wifi:HomeNet",
            ],
        )
        self.assertTrue(any(c.startswith("draw") for c in calls))
        self.assertFalse(any(c.startswith("paste") for c in calls))
        self.assertFalse((self.run_dir / "offline_since").exists())
        self.assertIn("restarting Wi-Fi, as the last update failed", self.log_text())
        self.assertIn("OK at", (self.run_dir / "last_result").read_text())

    def test_wakes_to_reconnect(self):
        for name, shell in SHELLS:
            with self.subTest(shell=name):
                if name != SHELLS[0][0]:
                    self.tearDown()
                    self.setUp()
                self.use_shell(name, shell)
                self.wake_scenario()

    def wifi_failures(self):
        return self.log_text().count("Wi-Fi did not connect")

    def timer_update(self, what):
        self.clear_calls()
        (self.run_dir / "next_epoch").write_text(str(int(time.time())))
        self.event("wakeupFromSuspend 0")
        self.wait_for(lambda: "update (scheduled): done" in self.log_text()[self.mark :] and self.update_idle(), what=what)
        self.mark = len(self.log_text())
        return self.calls()

    def wake_quiet(self, hours):
        # The working copy of the settings, which every update reads afresh.
        with open(self.run_dir / "config.sh", "a") as f:
            f.write(f'WAKE_QUIET="{hours}"\n')

    def wake_scenario(self):
        self.props({"com.lab126.wifid.currentEssid": "HomeNet"})
        self.ctl("start")
        self.wait_for(lambda: "curl" in self.calls() and self.update_idle(), what="first fetch")
        self.props({"com.lab126.powerd.state": "screenSaver"})
        self.event("goingToScreenSaver 1")
        self.wait_for(lambda: any(c.startswith("draw") for c in self.calls()), what="draw on sleep")
        self.mark = len(self.log_text())
        self.wake_quiet("")  # so the test passes whatever the time is now

        # Wi-Fi stuck in a way only a restart while awake clears: the first
        # update fails.
        (self.fake / "wifi_stuck").write_text("")
        (self.fake / "wifi_stuck_asleep").write_text("")
        calls = self.timer_update("first failure")
        self.assertNotIn("set com.lab126.wifid enable 0", calls)
        self.assertNotIn("set com.lab126.powerd wakeUp 1", calls)
        self.assertEqual(self.wifi_failures(), 1)

        # The next wakes the Kindle, reconnects, fetches, puts it back to
        # sleep and redraws, without the daemon treating the wake as a reader.
        calls = self.timer_update("wake to reconnect")
        order = [
            c
            for c in calls
            if c in ("set com.lab126.powerd wakeUp 1", "set com.lab126.wifid enable 0", "curl")
            or c.startswith("draw")
            or "powerButton" in c
        ]
        self.assertEqual(
            order[:4],
            ["set com.lab126.powerd wakeUp 1", "set com.lab126.wifid enable 0", "curl", "set com.lab126.powerd powerButton 1"],
        )
        self.assertTrue(any(c.startswith("draw") for c in order[4:]))
        self.assertFalse(any(c.startswith("paste") for c in calls))  # no OFFLINE SINCE
        after = calls[calls.index("set com.lab126.powerd powerButton 1") :]
        self.assertIn("set com.lab126.cmd wirelessEnable 0", after)  # Wi-Fi off again once asleep
        self.assertTrue(any("rtcWakeup" in c for c in after))
        self.assertEqual((self.fake / "props" / "com.lab126.powerd.state").read_text(), "screenSaver")
        log = self.log_text()
        self.assertIn("waking the Kindle to reconnect (Wi-Fi failures in a row: 1)", log)
        self.assertIn("event outOfScreenSaver (state active)", log)
        self.assertIn("back to sleep after waking to reconnect", log)
        self.assertNotIn("stopped the running update", log)
        self.assertNotIn("interrupted", log)
        self.assertEqual(self.wifi_failures(), 1)
        self.assertFalse((self.run_dir / "offline_since").exists())
        self.assertFalse((self.run_dir / "wifi_failures").exists())
        self.assertFalse((self.run_dir / "waking").exists())
        self.assertEqual((self.run_dir / "wifi_was").read_text().strip(), "0")  # still asleep, as before

        # Stuck again within the hour: no second wake yet.
        (self.fake / "wifi_stuck").write_text("")
        self.timer_update("failure after recovery")
        calls = self.timer_update("wake held back")
        self.assertIn("set com.lab126.wifid enable 0", calls)
        self.assertNotIn("set com.lab126.powerd wakeUp 1", calls)
        self.assertIn("not waking the Kindle to reconnect again until", self.log_text())
        self.assertEqual(self.wifi_failures(), 3)

        # An hour later: an error from the Worker isn't Wi-Fi's fault, so no
        # wake. "Connected" but unable to reach anything is.
        for name in ("wifi_stuck", "wifi_stuck_asleep"):
            (self.fake / name).unlink(missing_ok=True)
        self.timer_update("recovery")
        for flag, wakes in (("curl_fail", False), ("curl_no_network", True)):
            (self.run_dir / "last_wake").write_text("0")
            (self.fake / flag).write_text("")
            self.timer_update(flag)
            (self.fake / flag).unlink()
            calls = self.timer_update(f"after {flag}")
            self.assertEqual("set com.lab126.powerd wakeUp 1" in calls, wakes, flag)
            self.assertIn("curl", calls)

        # In the quiet hours: Wi-Fi is restarted, but the Kindle isn't woken
        # until they end.
        (self.run_dir / "last_wake").write_text("0")
        for name in ("wifi_stuck", "wifi_stuck_asleep"):
            (self.fake / name).write_text("")
        now = datetime.now(LONDON)
        start, end = ((now + timedelta(hours=h)).strftime("%H:%M") for h in (-1, 2))
        self.wake_quiet(f"{start}-{end}")
        for _ in range(3):
            calls = self.timer_update("quiet hours")
            self.assertNotIn("set com.lab126.powerd wakeUp 1", calls)
        self.assertIn("set com.lab126.wifid enable 0", calls)
        self.assertIn(f"not waking the Kindle to reconnect until {end}", self.log_text())
        # The update due as they end can start a little early, and still wakes it.
        now = datetime.now(LONDON)
        if now.second > 50:
            time.sleep(61 - now.second)
            now = datetime.now(LONDON)
        start, end = (now + timedelta(hours=-3)).strftime("%H:%M"), (now + timedelta(minutes=1)).strftime("%H:%M")
        self.wake_quiet(f"{start}-{end}")
        calls = self.timer_update("as the quiet hours end")
        self.assertIn("set com.lab126.powerd wakeUp 1", calls)
        self.assertIn("curl", calls)

    def test_falls_back_to_kindle_curl(self):
        # A bundled binary that can't run (e.g. wrong CPU) means using the Kindle's curl.
        (self.home / "bin" / "curl").write_text("not a binary\n")
        out = self.ctl("start")
        self.assertIn("Dashboard started.", out.stdout, out.stderr)
        self.wait_for(lambda: "curl" in self.calls() and self.update_idle(), what="first fetch")
        self.assertEqual(set((self.fake / "which.log").read_text().split()), {"system"})
        self.assertIn("bundled curl could not run here", self.log_text())

    def test_start_survives_hanging_curl(self):
        # A bundled curl that hangs at startup (as /dev/random did on the device)
        # must not hang Start: it is given 5 s, then the Kindle's curl is used.
        (self.home / "bin" / "curl").write_text("#!/bin/sh\nsleep 60\n")
        began = time.time()
        out = self.ctl("start")
        self.assertIn("Dashboard started.", out.stdout, out.stderr)
        self.assertLess(time.time() - began, 20)
        self.assertIn("bundled curl could not run here", self.log_text())

    def test_watchdog_stops_stuck_fetch(self):
        # curl stuck past its own time limit: the watchdog kills it (limit + 10 s).
        (self.home / "config.sh").write_text(
            f'DASHBOARD_URL="https://example.test/"\nDASHBOARD_TOKEN="{TOKEN}"\nFETCH_TIMEOUT=1\nWIFI_TIMEOUT=5\n'
        )
        (self.fake / "curl_delay").write_text("60")
        self.ctl("start")
        self.wait_for(lambda: "fetch failed" in self.log_text(), timeout=30, what="watchdog")
        self.wait_for(self.update_idle, timeout=10, what="update to finish")
        self.assertIn("FAILED", (self.run_dir / "last_result").read_text())

    def test_start_clears_stuck_copies(self):
        # A copy of ctl.sh stuck from an earlier Start is stopped by the next Start.
        stray = self.tmp / "old" / "dashboard" / "bin" / "ctl.sh"
        stray.parent.mkdir(parents=True)
        stray.write_text("sleep 300\n")
        proc = subprocess.Popen(["/bin/sh", str(stray)])
        try:
            time.sleep(0.3)
            self.ctl("start")
            proc.wait(timeout=10)
            self.assertIsNotNone(proc.returncode)
        finally:
            if proc.poll() is None:
                proc.kill()

    def test_start_rejects_placeholder_url(self):
        (self.home / "config.sh").write_text(
            f'DASHBOARD_URL="https://kindle-dashboard.YOUR-SUBDOMAIN.workers.dev/"\nDASHBOARD_TOKEN="{TOKEN}"\n'
        )
        out = self.ctl("start")
        self.assertIn("still says YOUR-SUBDOMAIN", out.stdout)
        self.assertNotEqual(out.returncode, 0)

    def test_refreshes_without_deep_sleep(self):
        # Plugged into a computer the Kindle stays on the sleep screen: no
        # readyToSuspend or wakeupFromSuspend. The periodic check refreshes.
        with open(self.home / "config.sh", "a") as f:
            f.write("TICK=1\n")
        self.ctl("start")
        self.wait_for(lambda: "curl" in self.calls() and self.update_idle(), what="first fetch")
        self.props({"com.lab126.powerd.state": "screenSaver"})
        self.event("goingToScreenSaver 1")
        self.wait_for(lambda: any("rtcWakeup" in c for c in self.calls()), what="wake timer set on sleep")
        self.clear_calls()
        (self.run_dir / "next_epoch").write_text(str(int(time.time()) - 5))
        self.wait_for(lambda: "curl" in self.calls() and self.update_idle(), timeout=10, what="timed refresh")
        self.assertTrue(any(c.startswith("draw") for c in self.calls()))
        self.assertIn("refresh due while on the sleep screen", self.log_text())
        self.assertIn("power: ", self.log_text())

    def test_clock_ticks_without_wifi(self):
        for name, shell in SHELLS:
            with self.subTest(shell=name):
                if name != SHELLS[0][0]:
                    self.tearDown()
                    self.setUp()
                self.use_shell(name, shell)
                self.clock_scenario()

    def clock_on(self, extra="", off=""):
        # On all night by default, so the tests pass whatever the time is now.
        cfg = self.home / "config.sh"
        cfg.write_text(cfg.read_text().replace("CLOCK=0", "CLOCK=1") + f'CLOCK_OFF="{off}"\n' + extra)

    def digits(self):
        return [c for c in self.calls() if c.startswith("digit")]

    def assert_clock_shows_now(self):
        # Within a minute either way: the next minute is shown early when it's
        # under 20 s away at bedtime, and the test itself takes time.
        shown = "".join((self.run_dir / "clock_shown").read_text().split())
        now = datetime.now(LONDON)
        self.assertIn(shown, {(now + timedelta(minutes=k)).strftime("%H%M") for k in (-1, 0, 1)})

    def clock_scenario(self):
        self.clock_on()
        out = self.ctl("start")
        self.assertIn("Dashboard started.", out.stdout, out.stderr)
        self.wait_for(lambda: "curl" in self.calls() and self.update_idle(), what="first fetch")

        # Sleep: the image, then the four clock digits on top of it.
        self.clear_calls()
        self.props({"com.lab126.powerd.state": "screenSaver"})
        self.event("goingToScreenSaver 1")
        self.wait_for(lambda: len(self.digits()) >= 4, what="clock drawn on sleep")
        calls = self.calls()
        first_digit = next(i for i, c in enumerate(calls) if c.startswith("digit"))
        self.assertTrue(any(c.startswith("draw") for c in calls[:first_digit]), calls)
        xs = clock_positions()
        self.assertEqual([c.split("x=")[1] for c in calls[first_digit : first_digit + 4]], xs)
        self.assert_clock_shows_now()

        # About to suspend: wake again within about a minute, for the clock.
        self.clear_calls()
        self.props({"com.lab126.powerd.state": "readyToSuspend"})
        self.event("readyToSuspend 5")
        self.wait_for(lambda: any("rtcWakeup" in c for c in self.calls()), what="clock wake timer")
        secs = int([c for c in self.calls() if "rtcWakeup" in c][-1].split()[-1])
        self.assertTrue(20 <= secs <= 80, secs)

        # Clock wake, no refresh due, and readyToSuspend straight after: deep
        # sleep is held off briefly, the digits are redrawn, Wi-Fi stays off.
        self.clear_calls()
        (self.run_dir / "clock_shown").write_text("x x x x\n")  # matches no digit, so all four are redrawn
        self.props({"com.lab126.powerd.state": "screenSaver"})
        self.event("wakeupFromSuspend 0")
        self.props({"com.lab126.powerd.state": "readyToSuspend"})
        self.event("readyToSuspend 5")
        self.wait_for(lambda: "set com.lab126.powerd deferSuspend 2" in self.calls(), what="clock tick")
        calls = self.calls()
        self.assertIn("set com.lab126.powerd deferSuspend 10", calls)
        self.assertGreaterEqual(len(self.digits()), 4)
        self.assertTrue(any("rtcWakeup" in c for c in calls))
        self.assertNotIn("curl", calls)
        self.assertNotIn("set com.lab126.cmd wirelessEnable 1", calls)
        self.assert_clock_shows_now()

        # Clock ticks are too frequent to log.
        log = self.log_text()
        self.assertNotIn("event wakeupFromSuspend", log)
        self.assertNotIn("event readyToSuspend", log)
        self.assertNotIn("holding off deep sleep", log)

        # Woken to read: no more clock drawing over the book.
        self.props({"com.lab126.powerd.state": "active"})
        self.event("outOfScreenSaver 1")
        self.wait_for(lambda: not (self.run_dir / "clock_shown").exists(), what="clock stopped")

    def test_clock_without_deep_sleep(self):
        # Plugged into a computer: no timer wakes, so the periodic check keeps the clock.
        self.clock_on("TICK=1\n")
        self.ctl("start")
        self.wait_for(lambda: "curl" in self.calls() and self.update_idle(), what="first fetch")
        self.props({"com.lab126.powerd.state": "screenSaver"})
        self.event("goingToScreenSaver 1")
        self.wait_for(lambda: len(self.digits()) >= 4, what="clock drawn on sleep")
        self.clear_calls()
        (self.run_dir / "clock_shown").write_text("x x x x\n")
        self.wait_for(lambda: len(self.digits()) >= 4, timeout=5, what="clock redrawn by the periodic check")
        self.assert_clock_shows_now()
        self.assertNotIn("curl", self.calls())

    def test_clock_off_for_the_night(self):
        for name, shell in SHELLS:
            with self.subTest(shell=name):
                if name != SHELLS[0][0]:
                    self.tearDown()
                    self.setUp()
                self.use_shell(name, shell)
                self.clock_off_scenario()

    def clock_off_scenario(self):
        # CLOCK_OFF hours around the time now: started an hour ago, two to go.
        now = datetime.now(LONDON)
        off = "-".join((now + timedelta(hours=h)).strftime("%H:%M") for h in (-1, 2))
        self.clock_on(off=off)
        self.ctl("start")
        self.wait_for(lambda: "curl" in self.calls() and self.update_idle(), what="first fetch")
        self.clear_calls()
        self.props({"com.lab126.powerd.state": "screenSaver"})
        self.event("goingToScreenSaver 1")
        shown = self.run_dir / "clock_shown"
        self.wait_for(lambda: shown.exists() and shown.read_text().strip() == "off", what="clock taken away")
        calls = self.calls()
        self.assertEqual(self.digits(), [])
        self.assertEqual([c.split()[1] for c in calls if c.startswith("paste")], ["noclock", "notime"])

        # About to suspend: the next wake is the refresh, not the next minute.
        self.clear_calls()
        due = int(time.time()) + 1500
        (self.run_dir / "next_epoch").write_text(str(due))
        self.props({"com.lab126.powerd.state": "readyToSuspend"})
        self.event("readyToSuspend 5")
        self.wait_for(lambda: any("rtcWakeup" in c for c in self.calls()), what="wake timer")
        secs = int([c for c in self.calls() if "rtcWakeup" in c][-1].split()[-1])
        self.assertTrue(1480 <= secs <= 1500, secs)

        # The refresh fetches and draws, and the clock stays away.
        self.clear_calls()
        (self.run_dir / "next_epoch").write_text(str(int(time.time())))
        self.props({"com.lab126.powerd.state": "screenSaver"})
        self.event("wakeupFromSuspend 0")
        self.wait_for(lambda: "curl" in self.calls() and self.update_idle(), what="night refresh")
        self.assertTrue(any(c.startswith("draw") for c in self.calls()))
        self.assertIn("noclock", " ".join(self.calls()))
        self.assertEqual(self.digits(), [])
        self.assertEqual(shown.read_text().strip(), "off")

    def test_start_without_config(self):
        (self.home / "config.sh").unlink()
        out = self.ctl("start")
        self.assertIn("No settings file found.", out.stdout)
        self.assertNotEqual(out.returncode, 0)


class BundledCurl(unittest.TestCase):
    """The real ARM curl, under qemu-arm if it is installed."""

    def setUp(self):
        self.qemu = os.environ.get("QEMU_ARM") or shutil.which("qemu-arm-static") or shutil.which("qemu-arm")
        if not self.qemu:
            self.skipTest("qemu-arm not available")
        self.curl = BIN / "curl"

    def test_runs_and_reports_version(self):
        out = subprocess.run([self.qemu, "-cpu", "cortex-a9", str(self.curl), "-V"], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertRegex(out.stdout, r"^curl 8\.\d+\.\d+ .*mbedTLS/3\.")
        self.assertIn("https", out.stdout)

    def test_never_reads_blocking_dev_random(self):
        # /dev/random blocks on the Kindle's kernel; only /dev/urandom is safe.
        out = subprocess.run(
            [self.qemu, "-cpu", "cortex-a9", "-strace", str(self.curl), "-V"], capture_output=True, text=True, timeout=60
        )
        trace = out.stdout + out.stderr
        self.assertIn('open("/dev/urandom"', trace)
        self.assertNotIn('open("/dev/random"', trace)


if __name__ == "__main__":
    print("shells:", ", ".join(name for name, _ in SHELLS))
    unittest.main(verbosity=2)
