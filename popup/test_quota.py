"""Offline tests for usage, first run and the Windows mascot."""
import importlib.machinery, importlib.util, json, os, queue, sys, tempfile, threading, time, unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import agy_anchor
_loader = importlib.machinery.SourceFileLoader("quota", os.path.join(HERE, "quota.pyw"))
_spec = importlib.util.spec_from_loader("quota", _loader)
q = importlib.util.module_from_spec(_spec)
_loader.exec_module(q)

GPT = {"name": "ChatGPT", "type": "gpt", "home": "profiles/codex"}
AGY = {"name": "Antigravity", "type": "agy", "home": "profiles/agy"}

USAGE = (
    "Model\tLimit\tRemaining\tResets\n"
    "Claude and GPT models\tWeekly Limit Remaining\t80%\t2026-12-28T00:00:00Z\n"
    "Gemini Models\tWeekly Limit Remaining\t5%\t2026-12-23T02:35:04Z\n"
    "Gemini Models\tFive Hour Limit Remaining\t63.5%\t\n"
    "Claude and GPT models\tFive Hour Limit Remaining\t100%\n"
)


def fake_run(table):
    """table: list of (args tail, Run) matched in order of calls."""
    calls = []

    def run(cmd, env=None, timeout=0):
        calls.append((cmd, env))
        for tail, r in table:
            if list(cmd[1:]) == tail:
                return r
        raise AssertionError(f"unexpected command {cmd}")
    run.calls = calls
    return run


def ok(out=""):
    return q.Run(0, out, False, False)


def bad(out="", code=1):
    return q.Run(code, out, False, False)


TIMEOUT = q.Run(-1, "", True, False)


class AgyUsage(unittest.TestCase):
    def test_rows_order_and_values(self):
        lims = q.parse_agy_usage(USAGE)
        self.assertEqual([l.label for l in lims],
                         ["Gemini 5 giờ", "Gemini tuần", "Claude/GPT 5 giờ", "Claude/GPT tuần"])
        self.assertEqual([l.left for l in lims], [63.5, 5.0, 100.0, 80.0])

    def test_reset_time_and_missing_reset(self):
        lims = {l.label: l for l in q.parse_agy_usage(USAGE)}
        want = datetime(2026, 12, 23, 2, 35, 4, tzinfo=timezone.utc).timestamp()
        self.assertEqual(lims["Gemini tuần"].reset, want)
        self.assertIsNone(lims["Gemini 5 giờ"].reset)        # empty cell
        self.assertIsNone(lims["Claude/GPT 5 giờ"].reset)    # no cell at all

    def test_garbage(self):
        self.assertEqual(q.parse_agy_usage(""), [])
        self.assertEqual(q.parse_agy_usage("Error: not signed in"), [])

    def test_email(self):
        self.assertEqual(q.find_email("Signed in as sample@example.invalid\n"), "sample@example.invalid")
        self.assertEqual(q.find_email("Signed in"), "")


class CodexReplies(unittest.TestCase):
    def test_seconds_and_labels(self):
        res = {"rateLimits": {"primary": {"usedPercent": 37, "windowDurationMins": 300, "resetsAt": 1798475880},
                              "secondary": {"usedPercent": 90.0, "windowDurationMins": 10080, "resetsAt": 1798900000}}}
        lims = q.parse_codex_limits(res)
        self.assertEqual([(l.label, l.left, l.reset) for l in lims],
                         [("5 giờ", 63.0, 1798475880.0), ("Tuần", 10.0, 1798900000.0)])

    def test_millis_iso_and_missing_reset(self):
        res = {"rateLimits": {"primary": {"usedPercent": 10, "windowDurationMins": 300, "resetsAt": 1798475880000},
                              "secondary": {"usedPercent": 20, "windowDurationMins": 10080}}}
        lims = q.parse_codex_limits(res)
        self.assertEqual(lims[0].reset, 1798475880.0)
        self.assertIsNone(lims[1].reset)
        res = {"rateLimits": {"primary": {"used_percent": 0, "resets_at": "2026-12-23T02:35:04Z"}}}
        lim = q.parse_codex_limits(res)[0]
        self.assertEqual(lim.label, "5 giờ")
        self.assertEqual(lim.left, 100.0)
        self.assertEqual(lim.reset, datetime(2026, 12, 23, 2, 35, 4, tzinfo=timezone.utc).timestamp())

    def test_empty(self):
        self.assertEqual(q.parse_codex_limits(None), [])
        self.assertEqual(q.parse_codex_limits({"rateLimits": None}), [])
        self.assertEqual(q.parse_codex_limits({"rateLimits": {"primary": None}}), [])

    def test_email(self):
        self.assertEqual(q.parse_codex_email({"account": {"type": "chatgpt", "email": "sample@example.invalid"}}), "sample@example.invalid")
        self.assertEqual(q.parse_codex_email({"account": None}), "")
        self.assertEqual(q.parse_codex_email(None), "")


class GptStates(unittest.TestCase):
    RL = {"result": {"rateLimits": {"primary": {"usedPercent": 37, "windowDurationMins": 300}}}}

    def test_ok(self):
        run = fake_run([(["login", "status"], ok("Logged in using ChatGPT"))])
        rpc = lambda codex, env, methods, timeout: {
            "account/rateLimits/read": self.RL, "account/read": {"result": {"account": {"email": "sample@example.invalid"}}}}
        r = q.check_gpt(GPT, "codex.exe", run=run, rpc=rpc)
        self.assertEqual((r.state, r.email, r.limits[0].left), ("ok", "sample@example.invalid", 63.0))
        self.assertEqual(run.calls[0][1]["CODEX_HOME"], "profiles/codex")

    def test_popup_only_asks_for_usage(self):
        run = fake_run([(["login", "status"], ok())])
        rpc = Mock(return_value={"account/rateLimits/read": self.RL})
        res = q.check_gpt(GPT, "codex.exe", run=run, rpc=rpc, include_email=False)
        self.assertEqual(rpc.call_args.args[2], ["account/rateLimits/read"])
        self.assertEqual((res.state, res.email), ("ok", ""))

    def test_logged_out(self):
        run = fake_run([(["login", "status"], bad("Not logged in"))])
        rpc = lambda *a: self.fail("must not ask app-server when logged out")
        self.assertEqual(q.check_gpt(GPT, "codex.exe", run=run, rpc=rpc).state, "out")

    def test_timeout_is_not_logged_out(self):
        run = fake_run([(["login", "status"], TIMEOUT)])
        r = q.check_gpt(GPT, "codex.exe", run=run, rpc=lambda *a: None)
        self.assertEqual(r.state, "unknown")
        self.assertEqual(r.reason, "hết giờ chờ")

    def test_network_error_is_not_logged_out(self):
        run = fake_run([(["login", "status"], bad("error sending request: connection timed out"))])
        self.assertEqual(q.check_gpt(GPT, "codex.exe", run=run, rpc=lambda *a: None).state, "unknown")

    def test_app_server_timeout(self):
        run = fake_run([(["login", "status"], ok())])
        self.assertEqual(q.check_gpt(GPT, "codex.exe", run=run, rpc=lambda *a: {}).state, "unknown")
        self.assertEqual(q.check_gpt(GPT, "codex.exe", run=run, rpc=lambda *a: None).state, "unknown")

    def test_app_server_errors(self):
        run = fake_run([(["login", "status"], ok())])
        auth = lambda *a: {"account/rateLimits/read": {"error": {"code": -1, "message": "401 Unauthorized"}}}
        net = lambda *a: {"account/rateLimits/read": {"error": {"message": "stream error: connection reset"}}}
        self.assertEqual(q.check_gpt(GPT, "codex.exe", run=run, rpc=auth).state, "out")
        self.assertEqual(q.check_gpt(GPT, "codex.exe", run=run, rpc=net).state, "unknown")

    def test_no_codex(self):
        self.assertEqual(q.check_gpt(GPT, None).state, "unknown")


class AgyStates(unittest.TestCase):
    def test_no_agy(self):
        r = q.check_agy(AGY, None)
        self.assertEqual((r.state, r.reason), ("unknown", "không tìm thấy agy"))

    def test_ok_and_env(self):
        run = fake_run([(["login", "--status"], ok("Signed in as sample@example.invalid")), (["usage"], ok(USAGE))])
        r = q.check_agy(AGY, "agy.exe", run=run)
        self.assertEqual((r.state, r.email, len(r.limits)), ("ok", "sample@example.invalid", 4))
        env = run.calls[0][1]
        self.assertEqual(env["USERPROFILE"], "profiles\\agy")
        self.assertEqual(env["HOME"], "profiles/agy")
        self.assertEqual(env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"], "1")
        self.assertEqual(env["AGY_CLI_DISABLE_AUTO_UPDATE"], "1")

    def test_default_home_env(self):
        env = q.agy_env("")
        self.assertEqual(env["AGY_CLI_DISABLE_AUTO_UPDATE"], "1")
        self.assertEqual(env.get("USERPROFILE"), os.environ.get("USERPROFILE"))
        self.assertEqual(env.get("AGY_CLI_FORCE_FILE_TOKEN_STORAGE"), os.environ.get("AGY_CLI_FORCE_FILE_TOKEN_STORAGE"))

    def test_logged_out(self):
        run = fake_run([(["login", "--status"], bad("Not signed in"))])
        self.assertEqual(q.check_agy(AGY, "agy.exe", run=run).state, "out")

    def test_timeouts_are_not_logged_out(self):
        run = fake_run([(["login", "--status"], TIMEOUT)])
        self.assertEqual(q.check_agy(AGY, "agy.exe", run=run).state, "unknown")
        run = fake_run([(["login", "--status"], ok("Signed in as sample@example.invalid")), (["usage"], TIMEOUT)])
        r = q.check_agy(AGY, "agy.exe", run=run)
        self.assertEqual((r.state, r.email), ("unknown", "sample@example.invalid"))

    def test_usage_failures(self):
        run = fake_run([(["login", "--status"], ok()), (["usage"], bad("fetch failed: getaddrinfo ENOTFOUND"))])
        self.assertEqual(q.check_agy(AGY, "agy.exe", run=run).state, "unknown")
        run = fake_run([(["login", "--status"], ok()), (["usage"], bad("Session expired, please sign in"))])
        self.assertEqual(q.check_agy(AGY, "agy.exe", run=run).state, "out")


class Display(unittest.TestCase):
    def test_colours(self):
        self.assertEqual(q.bar_color(100), q.NORMAL)
        self.assertEqual(q.bar_color(40.1), q.NORMAL)
        self.assertEqual(q.bar_color(40), q.AMBER)
        self.assertEqual(q.bar_color(15), q.AMBER)
        self.assertEqual(q.bar_color(14.9), q.RED)
        self.assertEqual(q.bar_color(0), q.RED)

    def test_clock(self):
        now = datetime(2026, 12, 22, 22, 3).timestamp()
        self.assertEqual(q.fmt_clock(datetime(2026, 12, 22, 22, 58).timestamp(), now), "22:58")
        self.assertEqual(q.fmt_clock(datetime(2026, 12, 23, 9, 5).timestamp(), now), "09:05 23/12")
        lim = q.Limit("5 giờ", 63.0, datetime(2026, 12, 22, 22, 58).timestamp())
        self.assertEqual(q.limit_text(lim, now), "còn 63% · có lại 22:58")
        self.assertEqual(q.limit_text(q.Limit("Tuần", 5, None), now), "còn 5%")

    def test_duplicates(self):
        accs = [{"name": "A", "type": "gpt"}, {"name": "B", "type": "gpt"}, {"name": "C", "type": "agy"},
                {"name": "D", "type": "gpt"}, {"name": "E", "type": "agy"}]
        emails = {0: "sample@example.invalid", 1: "SAMPLE@example.invalid ", 2: "sample@example.invalid", 3: "", 4: "sample@example.invalid"}
        self.assertEqual(q.find_duplicates(accs, emails), {1: "A", 4: "C"})
        self.assertEqual(q.find_duplicates(accs, {}), {})

    def test_once_lines(self):
        now = datetime(2026, 12, 22, 22, 3).timestamp()
        res = q.Result("ok", "", [q.Limit("5 giờ", 63, None)])
        self.assertEqual(q.once_lines(GPT, res, None, now), ["ChatGPT | 5 giờ | còn 63%"])
        self.assertEqual(q.once_lines(GPT, q.Result("out"), "X"), ["ChatGPT | Bị đăng xuất | Trùng nick với X"])
        self.assertIn("Chưa đọc được", q.once_lines(GPT, q.Result("unknown", reason="hết giờ chờ"))[0])

    def test_login_url(self):
        u = None
        u = q.better_url(u, "http://localhost:1455.")
        self.assertEqual(u, "http://localhost:1455")
        u = q.better_url(u, "https://login.example.invalid/oauth/authorize?x=1")
        self.assertEqual(u, "https://login.example.invalid/oauth/authorize?x=1")
        self.assertEqual(q.better_url(u, "http://localhost:1455/cb"), u)


class Files(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=HERE)
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.path = self.home / "accounts.json"
        env = patch.dict(os.environ, USERPROFILE=tmp.name, HOME=tmp.name)
        env.start()
        self.addCleanup(env.stop)

    def test_first_run(self):
        for codex, agy in [(False, False), (False, True), (True, False), (True, True)]:
            with self.subTest(codex=codex, agy=agy), patch.object(q, "find_agy", return_value=agy):
                if codex:
                    (self.home / ".codex").mkdir(exist_ok=True)
                path = self.home / f"{codex}-{agy}.json"
                attach, accounts = q.load_config(path)
                self.assertEqual(attach, "both")
                types = (["gpt"] if codex else []) + (["agy"] if agy else [])
                self.assertEqual([a["type"] for a in accounts], types)
                if codex:
                    self.assertEqual(accounts[0]["home"], str(self.home / ".codex"))
                if agy:
                    self.assertEqual(accounts[-1]["home"], "")
                self.assertTrue(path.is_file())
                with patch.object(q, "detect_accounts", side_effect=AssertionError):
                    self.assertEqual(q.load_config(path), (attach, accounts))

    def test_example_and_existing_list(self):
        mode, accs = q.load_config(Path(HERE) / "accounts.example.json")
        self.assertEqual((mode, len(accs)), ("both", 2))
        self.path.write_text(json.dumps(accs), encoding="utf-8-sig")
        self.assertEqual(q.load_config(self.path), (mode, accs))

    def test_attach(self):
        for mode in ("claude", "chatgpt", "agy"):
            self.path.write_text(json.dumps({"attach": mode, "accounts": []}), encoding="utf-8")
            self.assertEqual(q.load_config(self.path), (mode, []))
        self.path.write_text('{"attach":"other","accounts":[]}', encoding="utf-8")
        with self.assertRaises(ValueError):
            q.load_config(self.path)


class _FakePipe:
    def __init__(self, on_write=None):
        self._q = queue.Queue()
        self._on_write = on_write
        self.closed = False

    def write(self, data):
        if self.closed:
            raise OSError("closed")
        if self._on_write:
            self._on_write(data)

    def flush(self):
        if self.closed:
            raise OSError("closed")

    def push(self, line):
        self._q.put(line)

    def readline(self):
        return self._q.get()

    def close(self):
        self.closed = True
        self._q.put("")


class _FakeHelper:
    def __init__(self, replies, gate=None):
        self.replies = list(replies)
        self.queries = []
        self.terminated = False
        self.stdout = _FakePipe()
        self._gate = gate
        self.stdin = _FakePipe(self._handle)

    def _handle(self, data):
        self.queries.append(data.strip())
        if self._gate is not None:
            self._gate.wait(2.0)
        reply = self.replies.pop(0) if self.replies else ""
        self.stdout.push(reply)
        if reply == "":
            self.terminated = True

    def poll(self):
        return 1 if self.terminated or self.stdin.closed else None

    def terminate(self):
        self.terminated = True
        self.stdout.push("")


class AgyAnchorTests(unittest.TestCase):
    def _wait_until(self, pred, timeout=1.5):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if pred():
                return True
            time.sleep(0.01)
        return pred()

    def test_nonblocking_lookup_and_clear(self):
        gate = threading.Event()
        helper = _FakeHelper(["300 650 176 29\n", "none\n"], gate=gate)
        tracker = agy_anchor.AgyAnchor(
            client_origin=lambda h: (100, 50),
            spawn=lambda: helper,
            poll_interval=0.02,
        )
        self.addCleanup(tracker.close)
        self.assertIsNone(tracker.get(100))
        gate.set()
        self.assertTrue(self._wait_until(lambda: tracker.get(100) == (200, 600, 176, 29)))
        self.assertTrue(self._wait_until(lambda: len(helper.queries) >= 2 and tracker.get(100) is None))
        self.assertIsNone(tracker.get(None))

    def test_switch_hwnd_does_not_leak_old_rect(self):
        gate = threading.Event()
        helper = _FakeHelper(["300 650 176 29\n", "400 700 180 30\n"])
        tracker = agy_anchor.AgyAnchor(
            client_origin=lambda h: (100, 50),
            spawn=lambda: helper,
            poll_interval=0.05,
        )
        self.addCleanup(tracker.close)
        self.assertIsNone(tracker.get(100))
        self.assertTrue(self._wait_until(lambda: tracker.get(100) == (200, 600, 176, 29)))
        helper._gate = gate
        self.assertIsNone(tracker.get(200))
        gate.set()
        self.assertTrue(self._wait_until(lambda: tracker.get(200) == (300, 650, 180, 30)))

    def test_dead_helper_respects_restart_cooldown(self):
        now = [100.0]
        spawns = []

        def spawn():
            h = _FakeHelper([""] if not spawns else ["250 550 176 29\n"])
            spawns.append(h)
            return h

        tracker = agy_anchor.AgyAnchor(
            client_origin=lambda h: (50, 50),
            spawn=spawn,
            poll_interval=0.02,
            restart_cooldown=15.0,
            clock=lambda: now[0],
        )
        self.addCleanup(tracker.close)
        self.assertIsNone(tracker.get(100))
        self.assertTrue(self._wait_until(lambda: len(spawns) == 1 and len(spawns[0].queries) == 1))
        time.sleep(0.08)
        self.assertEqual(len(spawns), 1)
        self.assertIsNone(tracker.get(100))
        now[0] += 16.0
        self.assertTrue(self._wait_until(lambda: tracker.get(100) == (200, 500, 176, 29)))
        self.assertEqual(len(spawns), 2)

    def test_close_stops_helper(self):
        helper = _FakeHelper(["300 650 176 29\n"])
        tracker = agy_anchor.AgyAnchor(
            client_origin=lambda h: (100, 50),
            spawn=lambda: helper,
            poll_interval=0.5,
        )
        self.assertIsNone(tracker.get(100))
        self.assertTrue(self._wait_until(lambda: tracker.get(100) == (200, 600, 176, 29)))
        tracker.close()
        self.assertTrue(helper.stdin.closed)
        self.assertIsNone(tracker.get(100))


@unittest.skipUnless(os.name == "nt", "Windows only")
class Windows(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        loader = importlib.machinery.SourceFileLoader("popup", os.path.join(HERE, "quota-popup.pyw"))
        cls.p = importlib.util.module_from_spec(importlib.util.spec_from_loader("popup", loader))
        loader.exec_module(cls.p)

    def setUp(self):
        p = self.p
        self.api = api = Mock()
        self.order = [1, 2]

        def enum(callback, _):
            for h in self.order:
                if not callback(h, 0):
                    break

        def window_class(h, name, length):
            name.value = "Other" if h == 13 else "Chrome_WidgetWin_1"

        def cloak(h, attr, ptr, size):
            ptr._obj.value = int(h == 8)

        api.EnumWindows.side_effect = enum
        api.GetClassNameW.side_effect = window_class
        api.IsWindowVisible.side_effect = lambda h: h != 3
        api.IsIconic.side_effect = lambda h: h == 4
        api.GetWindow.side_effect = lambda h, flag: h == 5
        api.GetWindowLongW.side_effect = lambda h, flag: 0x80 if h == 6 else 0
        api.GetWindowTextLengthW.side_effect = lambda h: 0 if h == 9 else 7
        api.MonitorFromWindow.side_effect = lambda h, flag: h != 10
        dwm = Mock()
        dwm.DwmGetWindowAttribute.side_effect = cloak
        fake = patch.multiple(p, u32=api, dwm=dwm,
                              client=lambda h: (0, 0, 100, 100) if h == 7 else (0, 0, 900, 700),
                              process_name=lambda h: {1: "claude.exe", 11: "other.exe",
                                                      12: "antigravity.exe", 13: "antigravity.exe"}.get(h, "chatgpt.exe"))
        fake.start()
        self.addCleanup(fake.stop)

    def test_foreground_and_filter(self):
        self.assertEqual(self.p.find_target(2, "both"), (2, "chatgpt"))
        self.assertEqual(self.p.find_target(1, "both"), (1, "claude"))
        self.assertEqual(self.p.find_target(1, "chatgpt"), (2, "chatgpt"))
        self.assertEqual(self.p.find_target(2, "claude"), (1, "claude"))
        self.assertEqual(self.p.find_target(11, "both"), (1, "claude"))

    def test_agy_target_and_class(self):
        self.assertEqual(self.p.find_target(12, "both"), (12, "agy"))
        self.assertEqual(self.p.find_target(12, "agy"), (12, "agy"))
        self.assertEqual(self.p.find_target(12, "claude"), (1, "claude"))
        self.assertEqual(self.p.find_target(12, "chatgpt"), (2, "chatgpt"))
        self.assertEqual(self.p.find_target(13, "agy"), (None, None))
        self.order = [12]
        self.assertEqual(self.p.find_target(11, "both"), (12, "agy"))
        self.assertEqual(self.p.find_target(11, "agy"), (12, "agy"))

    def test_agy_position_hide_and_drag(self):
        p = self.p
        ui = p.Mini.__new__(p.Mini)
        ui.attach, ui.settings, ui.n = "both", {}, round
        ui.last_fg = ui.target = ui.app = ui.anchor = ui.btn = ui.drag = ui.hover = None
        ui.mouse = ui.open = ui.was_front = ui.over_pet = False
        ui.next_scan = 0
        ui.root, ui.pet, ui.pop = Mock(), Mock(), Mock()
        ui.root.winfo_pointerxy.return_value = (0, 0)
        ui.pet.h, ui.pop.h = 1001, 1002
        ui.pet.holds.return_value = False
        ui.paint, ui._pet_over = Mock(), Mock()
        ui.agy = Mock()
        self.api.GetAsyncKeyState.return_value = 0

        # No button found (e.g. settings page or helper not ready) => hidden
        self.api.GetForegroundWindow.return_value = 12
        ui.agy.get.return_value = None
        ui.open = True
        ui._follow()
        self.assertFalse(ui.open)
        ui.pet.hide.assert_called_once()
        ui.pop.hide.assert_called_once()
        ui.paint.assert_not_called()

        # Button found => right of model selector, vertically centred
        ui.agy.get.return_value = (200, 600, 176, 29)
        ui._follow()
        self.assertEqual(ui._pet_xy(), (382, 602))
        self.assertEqual(ui.paint.call_count, 1)

        # Drag stores offset relative to the button under settings["agy"]
        p.CLICKS.clear()
        p.CLICKS.append((ui.pet.h, "down"))
        ui.root.winfo_pointerxy.return_value = (380, 610)
        self.api.GetAsyncKeyState.return_value = -32768
        ui._clicks()
        ui.root.winfo_pointerxy.return_value = (395, 604)
        ui._clicks()
        self.assertEqual(ui.off, [21, -6])
        self.assertEqual(ui._pet_xy(), (397, 596))
        self.api.GetAsyncKeyState.return_value = 0
        with patch.object(p.q, "save_settings") as save:
            ui._clicks()
        self.assertEqual(ui.settings["agy"], [21, -6])
        save.assert_called_once_with(ui.settings)

        # Button disappears again => hidden
        ui.open = True
        ui.agy.get.return_value = None
        ui._follow()
        self.assertFalse(ui.open)
        self.assertEqual(ui.pet.hide.call_count, 2)
        self.assertEqual(ui.pop.hide.call_count, 2)

        # Switching to Claude clears agy target and keeps Claude behaviour
        self.api.GetForegroundWindow.return_value = 1
        ui._follow()
        ui.agy.get.assert_called_with(None)
        self.assertEqual(ui.app, "claude")
        self.assertEqual(ui._pet_xy(), (178, 667))

    def test_ignore_helpers(self):
        self.order = list(range(3, 12))
        self.assertEqual(self.p.find_target(3, "both"), (None, None))
        self.order.append(2)
        self.assertEqual(self.p.find_target(6, "both"), (2, "chatgpt"))

    def test_switch_and_hide(self):
        ui = self.p.Mini.__new__(self.p.Mini)
        ui.attach, ui.settings, ui.n = "both", {"claude": [150, 40]}, round
        ui.last_fg = ui.target = ui.app = None
        ui.mouse = ui.open = ui.was_front = False
        ui.pet, ui.pop, ui.paint, ui._clicks = Mock(), Mock(), Mock(), Mock()
        self.api.GetAsyncKeyState.return_value = 0
        self.api.GetForegroundWindow.side_effect = [1, 2, 1, 11]
        for position in [(150, 660), (178, 640), (150, 660)]:
            ui._follow()
            self.assertEqual(ui._pet_xy(), position)
        self.assertEqual(ui.paint.call_count, 3)
        self.order = []
        ui._follow()
        ui.pop.hide.assert_called_once()
        ui.pet.hide.assert_called_once()

    def test_empty_and_logged_out_cards(self):
        p = self.p
        ui = p.Mini.__new__(p.Mini)
        ui.root, ui.s, ui.settings = Mock(), 1, {}
        with patch.object(p, "Layer", side_effect=[Mock(), Mock()]), patch.object(p.tk, "Menu"):
            ui._build()
        ui.target, ui.anchor, ui.off = 2, (0, 0, 900, 700), [178, 78]
        ui.pending, ui.results, ui.good, ui.notes = set(), {}, {}, {}
        ui.updated, ui.login = p.time.time(), None
        ui.accounts = []
        ui._toggle(True)
        self.assertGreater(ui.pop.draw.call_args.args[0].width, 170)
        for acc in (GPT, AGY):
            ui.accounts = [acc]
            ui.results = {0: p.q.Result("out")}
            ui._toggle(True)
            self.assertEqual(ui.hover, 0)
            self.assertIn("Chưa đăng nhập", ui.detail(*ui.cells()[0])[1])
            self.assertIsNotNone(ui.card)


class Pools(unittest.TestCase):
    def test_tightest_limit_decides(self):
        lims = [q.Limit("Gemini 5 giờ", 100, 10), q.Limit("Gemini tuần", 2, 99), q.Limit("Claude/GPT 5 giờ", 34, 5),
                q.Limit("Claude/GPT tuần", 67, 50)]
        got = q.pools(lims)
        self.assertEqual([n for n, _ in got], ["Gemini", "Claude/GPT"])
        self.assertEqual([q.tightest(l).left for _, l in got], [2, 34])
        self.assertEqual(q.pools([q.Limit("5 giờ", 1, 1), q.Limit("Tuần", 0, 2)])[0][0], "")
        self.assertEqual(q.tightest([q.Limit("5 giờ", 0, 1), q.Limit("Tuần", 0, 2)]).label, "Tuần")


if __name__ == "__main__":
    unittest.main(verbosity=1)
