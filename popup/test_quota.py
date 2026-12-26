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

    def _make_mini(self, accounts, settings=None, accounts_path=None, settings_path=None):
        p = self.p
        ui = p.Mini.__new__(p.Mini)
        ui.root, ui.s = Mock(), 1
        ui.settings = {} if settings is None else settings
        ui.accounts = [dict(a) for a in accounts]
        ui.accounts_path = accounts_path
        ui.settings_path = settings_path
        ui.out, ui.jobs = queue.Queue(), queue.Queue()
        ui.pending, ui.busy = set(), set()
        ui.results, ui.good, ui.notes, ui.was_in, ui.dups, ui._emails = {}, {}, {}, {}, {}, {}
        ui.updated, ui.login, ui.tools = p.time.time(), None, {}
        ui._seq = 0
        ui._tokens = [ui._new_token() for _ in ui.accounts]
        with patch.object(p, "Layer", side_effect=[Mock(), Mock()]), patch.object(p.tk, "Menu"):
            ui._build()
        ui.target, ui.anchor, ui.off = 2, (0, 0, 900, 700), [178, 78]
        def _record_draw(img, x, y):
            ui.pop.box = (x, y, img.width, img.height)
        ui.pop.draw.side_effect = _record_draw
        return ui

    def test_popup_shows_email_every_state_and_login_hint(self):
        p = self.p
        self.assertTrue(p.Mini.include_email)
        settings = {}
        p.q.remember_email(settings, GPT, "remembered@example.invalid", path=None)
        ui = self._make_mini([GPT], settings=settings)

        # loading
        ui.pending = {0}
        _, rows = ui.detail(*ui.cells()[0])
        self.assertIn("remembered@example.invalid", rows)
        self.assertIn("Đang đọc…", rows)

        # ok
        ui.pending = set()
        lim = p.q.Limit("5 giờ", 63.0, None)
        ui.results[0] = p.q.Result("ok", "remembered@example.invalid", [lim])
        ui.good[0] = ui.results[0]
        _, rows = ui.detail(*ui.cells()[0])
        self.assertIn("remembered@example.invalid", rows)

        # unreadable with stale limits
        ui.results[0] = p.q.Result("unknown", "", reason="lỗi mạng")
        title, rows = ui.detail(*ui.cells()[0])
        self.assertIn("(số cũ)", title)
        self.assertIn("remembered@example.invalid", rows)

        # unreadable without stale limits
        ui.good.clear()
        _, rows = ui.detail(*ui.cells()[0])
        self.assertIn("remembered@example.invalid", rows)
        self.assertIn("lỗi mạng", rows)

        # logged out
        ui.results[0] = p.q.Result("out")
        _, rows = ui.detail(*ui.cells()[0])
        self.assertIn("remembered@example.invalid", rows)
        self.assertIn("Chưa đăng nhập", rows)

        # logging in again names the email to sign in with
        ui.login = p.q.Login(0, Mock(), ui._token_at(0))
        _, rows = ui.detail(*ui.cells()[0])
        self.assertTrue(any("remembered@example.invalid" in r for r in rows if isinstance(r, str)))
        ui.copied = p.time.time() + 10
        _, rows = ui.detail(*ui.cells()[0])
        self.assertTrue(any("remembered@example.invalid" in r for r in rows if isinstance(r, str)))

    def test_popup_remove_confirm_cancel_and_confirm_flow(self):
        p = self.p
        tmp = tempfile.TemporaryDirectory(dir=HERE)
        self.addCleanup(tmp.cleanup)
        acc_path = Path(tmp.name) / "accounts.json"
        home_dir = Path(tmp.name) / "codex_home"
        home_dir.mkdir()
        (home_dir / "keep.txt").write_text("ok", encoding="utf-8")
        a1 = {"type": "gpt", "name": "Nick 1", "home": str(home_dir)}
        a2 = {"type": "agy", "name": "Nick 2", "home": ""}
        acc_path.write_text(json.dumps({"attach": "both", "extra": 7, "accounts": [a1, a2]}), encoding="utf-8")
        settings = {}
        p.q.remember_email(settings, a1, "nick1@example.invalid", path=None)

        ui = self._make_mini([a1, a2], settings=settings, accounts_path=str(acc_path))
        ui.results = {0: p.q.Result("out"), 1: p.q.Result("ok", "nick2@example.invalid", [p.q.Limit("Gemini 5 giờ", 50, None)])}
        ui.good = {1: ui.results[1]}
        ui.open, ui.hover = True, 0
        ui.paint_pop()
        self.assertIsNotNone(ui.btn_remove)

        # Clicking remove enters confirm without starting login
        ui.start_login = Mock()
        bx, by = ui.pop.box[0], ui.pop.box[1]
        rx = bx + (ui.btn_remove[0] + ui.btn_remove[2]) // 2
        ry = by + (ui.btn_remove[1] + ui.btn_remove[3]) // 2
        ui._pick(rx, ry)
        ui.start_login.assert_not_called()
        self.assertEqual(ui.confirm_remove, ui._token_at(0))
        ctitle, crows = ui.confirm_detail(0)
        self.assertIn("Nick 1", ctitle)
        self.assertIn("nick1@example.invalid", crows)
        self.assertIsNotNone(ui.btn_confirm_yes)
        self.assertIsNotNone(ui.btn_confirm_no)

        # Clicking cancel exits confirm and keeps accounts intact
        nx = ui.pop.box[0] + (ui.btn_confirm_no[0] + ui.btn_confirm_no[2]) // 2
        ny = ui.pop.box[1] + (ui.btn_confirm_no[1] + ui.btn_confirm_no[3]) // 2
        ui._pick(nx, ny)
        self.assertIsNone(ui.confirm_remove)
        self.assertEqual(len(ui.accounts), 2)

        # Clicking remove then confirm removes only from accounts.json, updates UI immediately
        rx = ui.pop.box[0] + (ui.btn_remove[0] + ui.btn_remove[2]) // 2
        ry = ui.pop.box[1] + (ui.btn_remove[1] + ui.btn_remove[3]) // 2
        ui._pick(rx, ry)
        yx = ui.pop.box[0] + (ui.btn_confirm_yes[0] + ui.btn_confirm_yes[2]) // 2
        yy = ui.pop.box[1] + (ui.btn_confirm_yes[1] + ui.btn_confirm_yes[3]) // 2
        ui._pick(yx, yy)
        self.assertIsNone(ui.confirm_remove)
        self.assertEqual([a["name"] for a in ui.accounts], ["Nick 2"])
        saved = json.loads(acc_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["attach"], "both")
        self.assertEqual(saved["extra"], 7)
        self.assertEqual([a["name"] for a in saved["accounts"]], ["Nick 2"])
        self.assertTrue((home_dir / "keep.txt").is_file())


class EmailMemoryAndConfigRemove(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=HERE)
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def test_email_memory_keyed_by_type_and_home_persists_and_updates(self):
        settings_path = self.dir / "settings.json"
        home_a = str(self.dir / "codex_a")
        home_b = str(self.dir / "codex_b")
        a_gpt = {"name": "Nick A", "type": "gpt", "home": home_a}
        a_agy = {"name": "Agy A", "type": "agy", "home": home_a}
        b_gpt = {"name": "Nick B", "type": "gpt", "home": home_b}

        settings = {"claude": [100, 50]}
        self.assertTrue(q.remember_email(settings, a_gpt, "a@example.invalid", settings_path))
        self.assertTrue(q.remember_email(settings, a_agy, "agy@example.invalid", settings_path))
        self.assertTrue(q.remember_email(settings, b_gpt, "b@example.invalid", settings_path))
        # Never overwrite known email with empty/whitespace
        self.assertFalse(q.remember_email(settings, a_gpt, "", settings_path))
        self.assertFalse(q.remember_email(settings, a_gpt, "   ", settings_path))
        self.assertEqual(q.known_email(settings, a_gpt), "a@example.invalid")
        # Reload from disk: other settings preserved, keyed by type+home (not list order or name)
        reloaded = q.load_settings(settings_path)
        self.assertEqual(reloaded["claude"], [100, 50])
        self.assertEqual(q.known_email(reloaded, {"name": "Renamed", "type": "gpt", "home": home_a}), "a@example.invalid")
        self.assertEqual(q.known_email(reloaded, a_agy), "agy@example.invalid")
        self.assertEqual(q.known_email(reloaded, b_gpt), "b@example.invalid")
        # Signing in with a different email updates stored value
        self.assertTrue(q.remember_email(reloaded, a_gpt, "new-a@example.invalid", settings_path))
        self.assertEqual(q.known_email(q.load_settings(settings_path), a_gpt), "new-a@example.invalid")

    def test_remove_from_config_preserves_keys_and_folder_and_is_atomic(self):
        acc_path = self.dir / "accounts.json"
        folder = self.dir / "profile_1"
        folder.mkdir()
        marker = folder / "session.txt"
        marker.write_text("keep", encoding="utf-8")
        raw = {
            "attach": "agy",
            "custom": {"flag": True},
            "accounts": [
                {"type": "gpt", "name": "First", "home": str(folder), "note": "x"},
                {"type": "agy", "name": "Second", "home": "", "extra": 42},
            ],
        }
        acc_path.write_text(json.dumps(raw), encoding="utf-8")
        _, loaded = q.load_config(acc_path)
        with patch.object(q.os, "replace", wraps=os.replace) as repl:
            self.assertTrue(q.remove_account_from_config(loaded[0], acc_path, index=0))
        repl.assert_called_once()
        after = json.loads(acc_path.read_text(encoding="utf-8"))
        self.assertEqual(after["attach"], "agy")
        self.assertEqual(after["custom"], {"flag": True})
        self.assertEqual(after["accounts"], [{"type": "agy", "name": "Second", "home": "", "extra": 42}])
        self.assertTrue(marker.is_file())
        self.assertEqual([p.name for p in self.dir.glob(".tmp-*.json")], [])

    def test_remove_from_legacy_list_config_and_atomic_failure(self):
        acc_path = self.dir / "accounts.json"
        acc_path.write_text(json.dumps([
            {"type": "gpt", "name": "One", "home": str(self.dir / "p1")},
            {"type": "agy", "name": "Two", "home": ""},
        ]), encoding="utf-8")
        _, loaded = q.load_config(acc_path)
        with patch.object(q.os, "replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                q.remove_account_from_config(loaded[0], acc_path, index=0)
        # Original file untouched and temp file cleaned up
        self.assertEqual(len(json.loads(acc_path.read_text(encoding="utf-8"))), 2)
        self.assertEqual([p.name for p in self.dir.glob(".tmp-*.json")], [])
        # Normal removal on list format succeeds
        self.assertTrue(q.remove_account_from_config(loaded[0], acc_path, index=0))
        self.assertEqual(json.loads(acc_path.read_text(encoding="utf-8")), [{"type": "agy", "name": "Two", "home": ""}])


class RemovalRacesAndWindowUI(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=HERE)
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def _make_stub_app(self, accounts, acc_path, settings_path, settings=None):
        app = q.App.__new__(q.App)
        app.root = Mock()
        app.accounts = [dict(a) for a in accounts]
        app.settings = {} if settings is None else settings
        app.accounts_path = str(acc_path)
        app.settings_path = str(settings_path)
        app.out, app.jobs = queue.Queue(), queue.Queue()
        app.results, app.good, app.notes, app.was_in, app.dups, app._emails = {}, {}, {}, {}, {}, {}
        app.busy, app.pending = set(), set()
        app._seq = 0
        app._tokens = [app._new_token() for _ in app.accounts]
        app.confirm_remove, app.confirm_error = None, ""
        app.login, app.tools, app.updated, app.hover = None, {}, None, None
        app.render = Mock()
        app.render_all = Mock()
        app._rebuild_cards = Mock()
        app._header = Mock()
        app._alert = Mock()
        return app

    def test_removal_during_inflight_checks_routes_results_by_token(self):
        acc_path = self.dir / "accounts.json"
        settings_path = self.dir / "settings.json"
        a = {"name": "A", "type": "gpt", "home": str(self.dir / "a")}
        b = {"name": "B", "type": "gpt", "home": str(self.dir / "b")}
        c = {"name": "C", "type": "agy", "home": str(self.dir / "c")}
        acc_path.write_text(json.dumps({"attach": "both", "accounts": [a, b, c]}), encoding="utf-8")

        app = self._make_stub_app([a, b, c], acc_path, settings_path)
        app.refresh_all()
        queued = []
        while not app.jobs.empty():
            job = app.jobs.get_nowait()
            if job[0] == "check":
                queued.append(job)
        tok_a, tok_b, tok_c = [j[1] for j in queued]

        # Remove A while checks for A, B, C are in flight
        self.assertTrue(app.remove_account(0))
        self.assertEqual([x["name"] for x in app.accounts], ["B", "C"])
        self.assertEqual(app.pending, {0, 1})

        # Result for removed A must be ignored and must not land on B (now index 0)
        res_a = q.Result("ok", "a@example.invalid", [q.Limit("5 giờ", 10, None)])
        app._handle(("busy", tok_a))
        app._handle(("result", tok_a, res_a))
        self.assertNotIn(0, app.results)
        self.assertEqual(q.known_email(app.settings, a), "")

        # Result for B must land on index 0 (B), and C on index 1 (C)
        res_b = q.Result("ok", "b@example.invalid", [q.Limit("5 giờ", 75, None)])
        res_c = q.Result("out")
        app._handle(("busy", tok_b))
        app._handle(("result", tok_b, res_b))
        app._handle(("result", tok_c, res_c))
        self.assertIs(app.results[0], res_b)
        self.assertIs(app.results[1], res_c)
        self.assertEqual(q.known_email(q.load_settings(settings_path), b), "b@example.invalid")
        self.assertEqual(app.pending, set())

    def test_removal_during_login_other_and_same_account(self):
        acc_path = self.dir / "accounts.json"
        settings_path = self.dir / "settings.json"
        a = {"name": "A", "type": "gpt", "home": str(self.dir / "a")}
        b = {"name": "B", "type": "gpt", "home": str(self.dir / "b")}
        c = {"name": "C", "type": "agy", "home": str(self.dir / "c")}
        acc_path.write_text(json.dumps({"attach": "both", "accounts": [a, b, c]}), encoding="utf-8")

        app = self._make_stub_app([a, b, c], acc_path, settings_path)
        proc_b = Mock()
        lg_b = q.Login(1, proc_b, app._token_at(1))
        app.login = lg_b

        # Remove A (index 0) while B (index 1) is logging in
        self.assertTrue(app.remove_account(0))
        self.assertIs(app.login, lg_b)
        self.assertEqual(lg_b.idx, 0)
        app._handle(("url", lg_b, "https://login.example.invalid/auth"))
        self.assertEqual(lg_b.url, "https://login.example.invalid/auth")
        app._handle(("login_done", lg_b, 0))
        self.assertIsNone(app.login)
        job = app.jobs.get_nowait()
        self.assertEqual(job[0], "check")
        self.assertEqual(job[1], lg_b.token)
        self.assertEqual(job[2]["name"], "B")

        # Now start login on B (now index 0) and remove B itself
        proc_b2 = Mock()
        lg_b2 = q.Login(0, proc_b2, app._token_at(0))
        lg_b2.timer = Mock()
        app.login = lg_b2
        with patch.object(q, "kill_tree") as kt:
            self.assertTrue(app.remove_account(0))
            time.sleep(0.05)
        self.assertIsNone(app.login)
        self.assertTrue(lg_b2.cancelled)
        lg_b2.timer.cancel.assert_called_once()
        kt.assert_called_once_with(proc_b2)
        # Late messages for removed login are ignored and do not touch C (now index 0)
        app._handle(("url", lg_b2, "https://late.example.invalid"))
        app._handle(("login_done", lg_b2, 1))
        self.assertNotIn(0, app.notes)

    def test_window_cards_show_email_every_state_login_hint_and_confirm_remove(self):
        acc_path = self.dir / "accounts.json"
        settings_path = self.dir / "settings.json"
        a1 = {"name": "Nick 1", "type": "gpt", "home": str(self.dir / "p1")}
        a2 = {"name": "Nick 2", "type": "agy", "home": str(self.dir / "p2")}
        acc_path.write_text(json.dumps({"attach": "both", "accounts": [a1, a2]}), encoding="utf-8")
        settings = {}
        q.remember_email(settings, a1, "nick1@example.invalid", settings_path)

        root = q.tk.Tk()
        root.withdraw()
        self.addCleanup(lambda: root.winfo_exists() and root.destroy())
        with patch.object(q.App, "refresh_all"), patch.object(q.threading, "Thread"):
            app = q.App(root, [dict(a1), dict(a2)], settings,
                        accounts_path=str(acc_path), settings_path=str(settings_path))

        def card_texts(i):
            out = []
            def walk(w):
                try:
                    t = w.cget("text")
                    if t:
                        out.append(str(t))
                except q.tk.TclError:
                    pass
                for ch in w.winfo_children():
                    walk(ch)
            walk(app.cards[i])
            return out

        # loading
        self.assertIn("nick1@example.invalid", card_texts(0))
        self.assertIn("Xóa", card_texts(0))

        # ok
        app.results[0] = q.Result("ok", "nick1@example.invalid", [q.Limit("5 giờ", 80, None)])
        app.good[0] = app.results[0]
        app.render_all()
        self.assertIn("nick1@example.invalid", card_texts(0))

        # logged out
        app.results[0] = q.Result("out")
        app.render_all()
        self.assertIn("nick1@example.invalid", card_texts(0))
        self.assertIn("Bị đăng xuất", card_texts(0))

        # unreadable (stale and no stale)
        app.results[0] = q.Result("unknown", reason="lỗi mạng")
        app.render_all()
        self.assertIn("nick1@example.invalid", card_texts(0))
        app.good.clear()
        app.render_all()
        self.assertIn("nick1@example.invalid", card_texts(0))

        # logging in shows which email to sign in with
        app.login = q.Login(0, Mock(), app._token_at(0))
        app.render_all()
        self.assertTrue(any("nick1@example.invalid" in t and "Đăng nhập" in t for t in card_texts(0)))
        app.login = None

        # ask_remove shows confirm naming account and email, remove updates cards without restart
        app.ask_remove(0)
        texts = card_texts(0)
        self.assertTrue(any("Nick 1" in t for t in texts))
        self.assertTrue(any("nick1@example.invalid" in t for t in texts))
        self.assertTrue(app.remove_account(0))
        self.assertEqual(len(app.cards), 1)
        self.assertEqual([a["name"] for a in app.accounts], ["Nick 2"])
        self.assertEqual([a["name"] for a in json.loads(acc_path.read_text(encoding="utf-8"))["accounts"]], ["Nick 2"])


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
