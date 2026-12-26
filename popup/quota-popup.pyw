"""Linh vật trên cửa sổ Claude, ChatGPT hoặc Antigravity. Bấm để xem hạn mức."""
import ctypes
import importlib.machinery
import importlib.util
import os
import sys
import time
import tkinter as tk
from ctypes import wintypes as w

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import agy_anchor
_l = importlib.machinery.SourceFileLoader("quota", os.path.join(HERE, "quota.pyw"))
q = importlib.util.module_from_spec(importlib.util.spec_from_loader("quota", _l))
sys.modules["quota"] = q
_l.exec_module(q)

INK, SUB, TRACK, EDGE = "#1f1e1d", "#73726c", "#e6e4dc", "#dedcd3"
AMBER, RED, ORANGE = "#dd9a2e", "#d5453f", "#d97757"
AA = 4

u32 = ctypes.WinDLL("user32")
g32 = ctypes.WinDLL("gdi32")
k32 = ctypes.WinDLL("kernel32")
dwm = ctypes.WinDLL("dwmapi")
ENUM = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
for f, res, args in (
        (u32.GetForegroundWindow, w.HWND, []), (u32.SetForegroundWindow, w.BOOL, [w.HWND]),
        (u32.EnumWindows, w.BOOL, [ENUM, w.LPARAM]),
        (u32.MonitorFromWindow, w.HANDLE, [w.HWND, w.DWORD]),
        (u32.GetWindowTextLengthW, ctypes.c_int, [w.HWND]),
        (dwm.DwmGetWindowAttribute, w.LONG, [w.HWND, w.DWORD, ctypes.c_void_p, w.DWORD]),
        (u32.IsWindowVisible, w.BOOL, [w.HWND]), (u32.IsIconic, w.BOOL, [w.HWND]),
        (u32.GetWindow, w.HWND, [w.HWND, w.UINT]), (u32.GetClientRect, w.BOOL, [w.HWND, ctypes.POINTER(w.RECT)]),
        (u32.ClientToScreen, w.BOOL, [w.HWND, ctypes.POINTER(w.POINT)]),
        (u32.GetClassNameW, ctypes.c_int, [w.HWND, w.LPWSTR, ctypes.c_int]),
        (u32.GetWindowThreadProcessId, w.DWORD, [w.HWND, ctypes.POINTER(w.DWORD)]),
        (u32.SetWindowPos, w.BOOL, [w.HWND, w.HWND] + [ctypes.c_int] * 4 + [w.UINT]),
        (u32.GetWindowLongW, w.LONG, [w.HWND, ctypes.c_int]),
        (u32.GetDC, w.HDC, [w.HWND]), (u32.ReleaseDC, ctypes.c_int, [w.HWND, w.HDC]),
        (u32.GetAsyncKeyState, ctypes.c_short, [ctypes.c_int]),
        (g32.CreateCompatibleDC, w.HDC, [w.HDC]), (g32.DeleteDC, w.BOOL, [w.HDC]),
        (g32.SelectObject, w.HGDIOBJ, [w.HDC, w.HGDIOBJ]), (g32.DeleteObject, w.BOOL, [w.HGDIOBJ]),
        (g32.CreateDIBSection, w.HBITMAP, [w.HDC, ctypes.c_void_p, w.UINT, ctypes.POINTER(ctypes.c_void_p),
                                           w.HANDLE, w.DWORD]),
        (u32.UpdateLayeredWindow, w.BOOL, [w.HWND, w.HDC, ctypes.c_void_p, ctypes.c_void_p, w.HDC,
                                           ctypes.c_void_p, w.COLORREF, ctypes.c_void_p, w.DWORD]),
        (k32.OpenProcess, w.HANDLE, [w.DWORD, w.BOOL, w.DWORD]), (k32.CloseHandle, w.BOOL, [w.HANDLE]),
        (k32.QueryFullProcessImageNameW, w.BOOL, [w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)])):
    f.restype, f.argtypes = res, args


def process_name(h):
    pid = w.DWORD()
    u32.GetWindowThreadProcessId(h, ctypes.byref(pid))
    p = k32.OpenProcess(0x1000, False, pid.value)
    if not p:
        return ""
    try:
        buf, n = ctypes.create_unicode_buffer(1024), w.DWORD(1024)
        if k32.QueryFullProcessImageNameW(p, 0, buf, ctypes.byref(n)):
            return os.path.basename(buf.value).lower()
        return ""
    finally:
        k32.CloseHandle(p)


def window_app(h, attach):
    if not h or not u32.IsWindowVisible(h) or u32.IsIconic(h) or u32.GetWindow(h, 4):  # GW_OWNER
        return None
    if u32.GetWindowLongW(h, -20) & (0x80 | 0x08000000):  # tool window or no-activate
        return None
    _, _, width, height = client(h)
    if width <= 480 or height <= 320 or not u32.MonitorFromWindow(h, 0):
        return None
    cloaked = w.DWORD()
    dwm.DwmGetWindowAttribute(h, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
    if cloaked.value:
        return None
    app = {"claude.exe": "claude", "chatgpt.exe": "chatgpt", "antigravity.exe": "agy"}.get(process_name(h))
    if not app or attach not in ("both", app):
        return None
    if app in ("claude", "agy"):
        name = ctypes.create_unicode_buffer(64)
        u32.GetClassNameW(h, name, 64)
        if name.value != "Chrome_WidgetWin_1":
            return None
    elif not u32.GetWindowTextLengthW(h):
        return None
    return app


def client(h):
    r, p = w.RECT(), w.POINT(0, 0)
    u32.GetClientRect(h, ctypes.byref(r))
    u32.ClientToScreen(h, ctypes.byref(p))
    return p.x, p.y, r.right, r.bottom


def find_target(fg, attach):
    app = window_app(fg, attach)
    if app:
        return fg, app
    found = (None, None)

    def each(h, _):
        nonlocal found
        app = window_app(h, attach)
        if app:
            found = h, app
            return False
        return True
    u32.EnumWindows(ENUM(each), 0)
    return found


class BMI(ctypes.Structure):
    _fields_ = [("size", w.DWORD), ("w", w.LONG), ("h", w.LONG), ("planes", w.WORD), ("bits", w.WORD),
                ("comp", w.DWORD), ("isize", w.DWORD), ("xp", w.LONG), ("yp", w.LONG), ("used", w.DWORD),
                ("imp", w.DWORD), ("pal", w.DWORD)]


class WNDCLASS(ctypes.Structure):
    _fields_ = [("style", w.UINT), ("proc", ctypes.c_void_p), ("e1", ctypes.c_int), ("e2", ctypes.c_int),
                ("inst", w.HANDLE), ("icon", w.HANDLE), ("cursor", w.HANDLE), ("back", w.HANDLE),
                ("menu", w.LPCWSTR), ("name", w.LPCWSTR)]


PROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
for f, res, args in (
        (u32.DefWindowProcW, ctypes.c_ssize_t, [w.HWND, w.UINT, w.WPARAM, w.LPARAM]),
        (u32.RegisterClassW, w.ATOM, [ctypes.POINTER(WNDCLASS)]),
        (u32.LoadCursorW, w.HANDLE, [w.HANDLE, ctypes.c_void_p]),
        (u32.CreateWindowExW, w.HWND, [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD] + [ctypes.c_int] * 4
         + [w.HWND, w.HANDLE, w.HANDLE, ctypes.c_void_p])):
    f.restype, f.argtypes = res, args
CLICKS = []            # (window, "down" / "up" / "right"), handled later by the tk loop


@PROC
def _proc(h, m, wp, lp):
    kind = {0x201: "down", 0x203: "down", 0x202: "up", 0x205: "right"}.get(m)
    if kind:
        CLICKS.append((h, kind))
        return 0
    if m == 0x21:      # a click never activates us
        return 3
    return u32.DefWindowProcW(h, m, wp, lp)


_cls = WNDCLASS(0, ctypes.cast(_proc, ctypes.c_void_p), 0, 0, None, None,
                u32.LoadCursorW(None, 32649), None, None, "SaiVatQuota")
u32.RegisterClassW(ctypes.byref(_cls))


class Layer:
    """A borderless window with smooth per-pixel transparency that never takes the keyboard focus."""

    def __init__(self):
        self.h = u32.CreateWindowExW(0x08080080, "SaiVatQuota", "Quota", 0x80000000, 0, 0, 1, 1,
                                     None, None, None, None)     # layered, no focus, no taskbar
        self.shown, self.box = False, (0, 0, 0, 0)

    def draw(self, img, x, y):
        iw, ih = img.size
        self.box = (x, y, iw, ih)
        r, g, b, a = img.split()
        data = Image.merge("RGBA", [ImageChops.multiply(c, a) for c in (b, g, r)] + [a]).tobytes()
        sdc = u32.GetDC(None)
        dc = g32.CreateCompatibleDC(sdc)
        bits = ctypes.c_void_p()
        head = BMI(40, iw, -ih, 1, 32)
        bmp = g32.CreateDIBSection(sdc, ctypes.byref(head), 0, ctypes.byref(bits), None, 0)
        ctypes.memmove(bits, data, len(data))
        old = g32.SelectObject(dc, bmp)
        pos, size, src = w.POINT(x, y), w.SIZE(iw, ih), w.POINT(0, 0)
        blend = (ctypes.c_ubyte * 4)(0, 0, 255, 1)
        u32.UpdateLayeredWindow(self.h, sdc, ctypes.byref(pos), ctypes.byref(size), dc, ctypes.byref(src), 0,
                                ctypes.byref(blend), 2)
        g32.SelectObject(dc, old)
        g32.DeleteObject(bmp)
        g32.DeleteDC(dc)
        u32.ReleaseDC(None, sdc)

    def show(self, after):
        u32.SetWindowPos(self.h, after, 0, 0, 0, 0, 0x0053)     # no move, no size, no focus, show
        self.shown = True

    def hide(self):
        if self.shown:
            u32.SetWindowPos(self.h, None, 0, 0, 0, 0, 0x0097)
            self.shown = False

    def holds(self, x, y):
        bx, by, bw, bh = self.box
        return self.shown and bx <= x < bx + bw and by <= y < by + bh


class Mini(q.App):
    def __init__(self, root, accounts, settings, attach="both", **kw):
        self.attach = attach
        super().__init__(root, accounts, settings, **kw)

    def _build(self):
        self.root.withdraw()
        s = self.s
        self.n = lambda v: int(round(v * s))
        fonts = os.path.join(os.environ["SystemRoot"], "Fonts")
        self.f_text = ImageFont.truetype(os.path.join(fonts, "segoeui.ttf"), self.n(12))
        self.f_bold = ImageFont.truetype(os.path.join(fonts, "seguisb.ttf"), self.n(12))
        self.f_tiny = ImageFont.truetype(os.path.join(fonts, "segoeui.ttf"), self.n(10))
        self.art = {k: Image.open(os.path.join(HERE, "icon", k + ".png")).convert("RGBA")
                    for k in ("gpt", "gemini", "claude", "crab", "crab-nham")}
        self.pet, self.pop = Layer(), Layer()
        self.agy = agy_anchor.AgyAnchor()
        self.target = self.hover = self.drag = self.anchor = self.btn = None
        self.open = self.over_pet = self.blink = self.mouse = False
        self.copied, self.card, self.was_front = 0, None, False
        self.confirm_remove, self.confirm_error = None, ""
        self.btn_remove = self.btn_confirm_yes = self.btn_confirm_no = None
        self.app = self.last_fg = None
        self.next_scan = 0
        self.menu = tk.Menu(self.root, tearoff=0)
        self.menu.add_command(label="Đọc lại quota", command=self.refresh_all)
        self.menu.add_command(label="Tắt", command=self.close)
        self.root.after(200, self._tick)
        self.root.after(4000, self._wink)

    # ----- follow the foreground app, or stay behind unrelated windows -----

    def _tick(self):
        try:
            self._follow()
        except Exception:
            pass
        self.root.after(40, self._tick)

    def _follow(self):
        fg = u32.GetForegroundWindow()
        now = time.monotonic()
        if fg != self.last_fg or now >= self.next_scan:
            target, app = find_target(fg, self.attach)
            self.last_fg, self.next_scan = fg, now + 0.25
            if (target, app) != (self.target, self.app):
                self.target, self.app = target, app
                self.anchor = self.btn = self.drag = self.hover = None
                CLICKS.clear()
                if app:
                    off = self.settings.get(app)
                    if not (isinstance(off, list) and len(off) == 2 and all(type(v) is int for v in off)):
                        off = [self.n(6), 0] if app == "agy" else [self.n(178), self.n(33 if app == "claude" else 60)]
                    self.off = off
        agy = getattr(self, "agy", None)
        if not self.target:
            if agy:
                agy.get(None)
            self.btn = None
            self.open = False
            self.pop.hide()
            self.pet.hide()
            return
        if self.app == "agy":
            btn = agy.get(self.target) if agy else None
            if not btn:
                self.btn = self.anchor = self.drag = self.hover = None
                self.open = False
                CLICKS.clear()
                self.pop.hide()
                self.pet.hide()
                return
        else:
            if agy:
                agy.get(None)
            btn = None
        front = fg == self.target
        place = client(self.target)
        if place != self.anchor or btn != getattr(self, "btn", None):
            self.anchor, self.btn = place, btn
            self.paint()
        self._clicks()
        down = u32.GetAsyncKeyState(1) < 0
        if down and not self.mouse and self.open:
            x, y = self.root.winfo_pointerxy()
            if not self.pop.holds(x, y) and not self.pet.holds(x, y):
                self._toggle(False)
        self.mouse = down
        if front:
            after = w.HWND(-1)
        else:
            if self.open and self.was_front:     # the user went to another app
                self._toggle(False)
            u32.SetWindowPos(self.pet.h, w.HWND(-2), 0, 0, 0, 0, 0x0013)
            above = u32.GetWindow(self.target, 3)
            if above == self.pet.h:
                above = u32.GetWindow(self.pet.h, 3)
            after = above or w.HWND(0)
        self.was_front = front
        self.pet.show(after)
        if self.open:
            self.pop.show(after)

    def _pet_xy(self):
        x, y, cw, ch = self.anchor
        pw, ph = self.n(30), self.n(24)
        if self.app == "agy":
            bx, by, bw, bh = self.btn
            rx = bx + bw + self.off[0]
            ry = by + (bh - ph) // 2 + self.off[1]
            return (x + max(0, min(cw - pw, rx)), y + max(0, min(ch - ph, ry)))
        return (x + max(0, min(cw - pw, self.off[0])), y + max(0, min(ch - ph, ch - self.off[1])))

    # ----- mascot -----

    def _wink(self, shut=True):
        self.blink = shut
        self.paint_pet()
        self.root.after(140 if shut else 5200, lambda: self._wink(not shut))

    def _pet_over(self, on):
        self.over_pet = on
        self.paint_pet()

    def _clicks(self):
        x, y = self.root.winfo_pointerxy()
        over = self.pet.holds(x, y)
        if over != self.over_pet:
            self._pet_over(over)
        while CLICKS:
            h, kind = CLICKS.pop(0)
            if h == self.pet.h:
                if kind == "down":
                    self.drag = [x, y, self.off[0], self.off[1], False]
                elif kind == "right":
                    self._menu(x, y)
            elif h == self.pop.h and self.open:
                if kind == "down":
                    self._pick(x, y)
                elif kind == "right":
                    if getattr(self, "confirm_remove", None) is not None:
                        self.cancel_remove()
                    elif self.login:
                        self.cancel_login()
        d = self.drag
        if not d:
            return
        dx, dy = x - d[0], y - d[1]
        if u32.GetAsyncKeyState(1) < 0:
            if d[4] or abs(dx) + abs(dy) > 5:
                d[4] = True
                cw, ch = self.anchor[2:]
                pw, ph = self.n(30), self.n(24)
                if self.app == "agy" and self.btn:
                    bx, by, bw, bh = self.btn
                    base_x, base_y = bx + bw, by + (bh - ph) // 2
                    off = [max(-base_x, min(cw - pw - base_x, d[2] + dx)),
                           max(-base_y, min(ch - ph - base_y, d[3] + dy))]
                else:
                    off = [max(0, min(cw - pw, d[2] + dx)), max(ph, min(ch, d[3] - dy))]
                if off != self.off:
                    self.off = off
                    self.paint()
            return
        self.drag = None
        if d[4]:
            self.settings[self.app] = self.off
            q.save_settings(self.settings)
        else:
            self._toggle(not self.open)

    def _menu(self, x, y):
        self._toggle(False)
        u32.SetForegroundWindow(self.root.winfo_id())
        try:
            self.menu.tk_popup(x, y)
        finally:
            self.menu.grab_release()

    def _toggle(self, on):
        self.open, self.hover = on, None
        self.confirm_remove, self.confirm_error = None, ""
        if on:
            if self.accounts and not any(r.state == "ok" for r in self.results.values()):
                self.hover = 0
            if not self.pending and time.time() - (self.updated or 0) > 60:
                self.refresh_all()
            u32.SetForegroundWindow(w.HWND(self.target))
            self.paint_pop()
            self.pop.show(w.HWND(-1))
        else:
            self.pop.hide()
        self.paint_pet()

    # ----- drawing -----

    def _crab(self, wide):
        c = self.art["crab-nham" if self.blink else "crab"]
        return c.resize((self.n(wide), self.n(wide * 5 / 8)), Image.BOX)

    def paint_pet(self):
        if not self.anchor or (self.app == "agy" and not getattr(self, "btn", None)):
            return
        n = self.n
        img = Image.new("RGBA", (n(30), n(24)), (255, 255, 255, 1))      # almost invisible, so it is easy to click
        up = self.over_pet or self.open
        img.alpha_composite(self._crab(24), (n(3), n(4 if up else 6)))
        if any(r.state == "out" for r in self.results.values()):
            big = Image.new("RGBA", (n(9) * AA,) * 2)
            m = n(9) * AA
            ImageDraw.Draw(big).ellipse((2, 2, m - 2, m - 2), fill=RED, outline="white", width=n(1.5) * AA)
            img.alpha_composite(big.resize((n(9),) * 2, Image.LANCZOS), (n(20), 0))
        self.pet.draw(img, *self._pet_xy())

    def cells(self):
        """One ring per separate quota: (account number, kind, limits)."""
        out = []
        for i, a in enumerate(self.accounts):
            res = self.results.get(i)
            ps = q.pools(self.good[i].limits) if i in self.good else []
            if a["type"] == "gpt" or (res and res.state == "out" and not ps):
                out.append((i, "gpt" if a["type"] == "gpt" else "gemini", ps[0][1] if ps else []))
            else:
                # the user only wants Gemini here, not Antigravity's Claude/GPT quota
                out.append((i, "gemini", next((l for name, l in ps if "gemini" in name.lower()), [])))
        return out

    @staticmethod
    def split(limits):
        five = next((l for l in limits if "5 giờ" in l.label.lower()), None)
        week = next((l for l in limits if "tuần" in l.label.lower()), None)
        return five, week

    def layout(self):
        """x centre of every ring, and the card width."""
        n, xs, x, last = self.n, [], self.n(9), None
        cells = self.cells()
        for i, *_ in cells:
            new = last is not None and (self.accounts[i]["type"] != self.accounts[last]["type"]
                                        or (self.accounts[i]["type"] == "agy" and i != last))
            x += n(9) if new else 0
            xs.append(x + n(15))
            x += n(34)
            last = i
        return cells, xs, x + n(5)

    def _ring(self, i, kind, limits, lit):
        d = self.n(30) * AA
        big = Image.new("RGBA", (d, d))
        g = ImageDraw.Draw(big)
        res = self.results.get(i)
        out = bool(res and res.state == "out")
        wd = self.n(3) * AA
        m = wd // 2 + AA

        def arc(a, b, color):
            import math
            g.arc((m - wd // 2, m - wd // 2, d - m + wd // 2, d - m + wd // 2), a, b, fill=color, width=wd)
            r = d / 2 - m
            for t in (a, b):
                cx, cy = d / 2 + r * math.cos(math.radians(t)), d / 2 + r * math.sin(math.radians(t))
                g.ellipse((cx - wd / 2, cy - wd / 2, cx + wd / 2, cy + wd / 2), fill=color)
        gap = 17
        for lim, top in zip(self.split(limits), (True, False)):
            a, b = (180 + gap, 360 - gap) if top else (gap, 180 - gap)
            left = lim.left if lim and not out else None
            arc(a, b, "#f3c9c6" if out or (left is not None and left < 1) else TRACK)
            if left is not None and left >= 1:
                span = (b - a) * min(100, left) / 100
                color = RED if left < 15 else AMBER if left < 40 else INK
                arc(*((a, a + span) if top else (b - span, b)), color)
        img = big.resize((self.n(30),) * 2, Image.LANCZOS)
        size = self.n(15 if lit else 14)
        ic = self.art[kind].resize((size, size), Image.LANCZOS)
        if out:
            ic.putalpha(ic.getchannel("A").point(lambda v: v // 3))
        p = (self.n(30) - size) // 2
        img.alpha_composite(ic, (p, p))
        return img

    def detail(self, i, kind, limits):
        """(title, [(label, value, note, colour)] or a sentence)"""
        acc, res = self.accounts[i], self.results.get(i)
        email = self.account_email(i)
        email_line = email or "Chưa rõ email"
        title = acc["name"] + ({"gemini": " · Gemini", "claude": " · Claude/GPT"}[kind] if acc["type"] == "agy" else "")
        if self.login and self.login.idx == i:
            hint = f"Đăng nhập bằng {email}" if email else "Chưa rõ email"
            if time.time() < self.copied:
                return title, [hint, "Đã chép link, dán vào trình duyệt", "Chuột phải để hủy"]
            return title, [hint, "Đang chờ đăng nhập…", "Bấm đây để chép link"]
        if i in self.notes:
            return title, [email_line, self.notes[i], "Bấm đây để đăng nhập"]
        if res and res.state == "out":
            return title, [email_line, "Chưa đăng nhập", "Bấm đây để đăng nhập"]
        if not limits:
            if i in self.pending:
                return title, [email_line, "Đang đọc…"]
            return title, [email_line, res.reason if res and res.reason else "Chưa đọc được, sẽ thử lại"]
        rows = [email_line]
        for name, lim in zip(("5 giờ", "Tuần"), self.split(limits)):
            if lim:
                note = f"{q.fmt_clock(lim.reset)}" if lim.reset else ""
                rows.append((name, f"{int(round(lim.left))}%", note,
                             RED if lim.left < 15 else AMBER if lim.left < 40 else INK))
        if res and res.state != "ok":
            title += " (số cũ)"
        return title, rows

    def confirm_detail(self, i):
        acc = self.accounts[i]
        email_line = self.account_email(i) or "Chưa rõ email"
        rows = [email_line, "Chỉ gỡ khỏi accounts.json, không đăng xuất"]
        if getattr(self, "confirm_error", ""):
            rows.append(self.confirm_error)
        return f"Xóa {acc['name']}?", rows

    def paint_pop(self):
        n = self.n
        cells, xs, cw = self.layout()
        if self.hover is not None and self.hover >= len(cells):
            self.hover = None
        if not cells:
            message = "Chưa có tài khoản. Xem accounts.json"
            cw = int(self.f_text.getlength(message)) + n(24)
        pad, ph, gap = n(12), n(44), n(7)
        info = None
        confirming = False
        size = lambda t, f: int(f.getlength(t))
        rm_w, rm_h = size("Xóa", self.f_tiny) + n(12), n(18)
        yes_w = max(n(46), size("Xóa", self.f_bold) + n(18))
        no_w = max(n(46), size("Hủy", self.f_text) + n(18))
        btn_h, btn_gap = n(22), n(8)
        if self.hover is not None and self.hover < len(cells):
            idx = cells[self.hover][0]
            confirming = (getattr(self, "confirm_remove", None) is not None
                          and self.confirm_remove == self._token_at(idx))
            if confirming:
                title, rows = self.confirm_detail(idx)
                iw = max(size(title, self.f_bold), yes_w + btn_gap + no_w, *(size(r, self.f_text) for r in rows))
                info = (iw + n(24), n(30) + n(17) * len(rows) + n(30))
            else:
                title, rows = self.detail(*cells[self.hover])
                rows = [r for r in rows if r]
                iw = size(title, self.f_bold) + n(12) + rm_w
                for r in rows:
                    iw = max(iw, size(r, self.f_text) if isinstance(r, str) else n(78) + (size(r[2], self.f_text) + n(12) if r[2] else 0))
                info = (iw + n(24), n(30) + n(17) * len(rows))
        room = (info[1] + gap) if info else 0
        W, H = max(cw, info[0] if info else 0) + 2 * pad, ph + room + 2 * pad
        base = pad + room
        cards = [(pad, base, pad + cw, base + ph, ph // 2)]
        if info:
            ix = max(pad, min(pad + xs[self.hover] - info[0] // 2, W - pad - info[0]))
            cards.append((ix, pad, ix + info[0], pad + info[1], n(10)))
        shade = Image.new("L", (W * 2, H * 2))
        sg = ImageDraw.Draw(shade)
        for a, b, c, d, r in cards:
            sg.rounded_rectangle((a * 2, (b + n(2)) * 2, c * 2, (d + n(2)) * 2), r * 2, fill=40)
        big = Image.new("RGBA", shade.size, (40, 30, 20, 255))
        big.putalpha(shade.filter(ImageFilter.GaussianBlur(n(4) * 2)))
        bg = ImageDraw.Draw(big)
        for a, b, c, d, r in cards:
            bg.rounded_rectangle((a * 2, b * 2, c * 2 - 1, d * 2 - 1), r * 2, fill="white", outline=EDGE, width=2)
        if info:
            cx, cy, r = (pad + xs[self.hover]) * 2, (base + ph // 2) * 2, n(19) * 2
            bg.ellipse((cx - r, cy - r, cx + r, cy + r), fill="#f7efe9")
            a, b, c, d, _ = cards[1]
            if confirming:
                by2 = d - n(10)
                by1 = by2 - btn_h
                yx1, yx2 = a + n(12), a + n(12) + yes_w
                nx1, nx2 = yx2 + btn_gap, yx2 + btn_gap + no_w
                bg.rounded_rectangle((yx1 * 2, by1 * 2, yx2 * 2 - 1, by2 * 2 - 1), n(5) * 2, fill=RED)
                bg.rounded_rectangle((nx1 * 2, by1 * 2, nx2 * 2 - 1, by2 * 2 - 1), n(5) * 2, fill="white", outline=EDGE, width=2)
            else:
                rx2 = c - n(10)
                rx1 = rx2 - rm_w
                ry1 = b + n(6)
                ry2 = ry1 + rm_h
                bg.rounded_rectangle((rx1 * 2, ry1 * 2, rx2 * 2 - 1, ry2 * 2 - 1), n(5) * 2,
                                     fill="#fff6f5", outline="#f3c9c6", width=2)
        img = big.resize((W, H), Image.LANCZOS)
        g = ImageDraw.Draw(img)
        if not cells:
            g.text((pad + n(12), base + ph // 2), message, SUB, self.f_text, "lm")
        for k, ((i, kind, limits), x) in enumerate(zip(cells, xs)):
            img.alpha_composite(self._ring(i, kind, limits, False), (pad + x - n(15), base + (ph - n(30)) // 2))
        self.card = self.btn_remove = self.btn_confirm_yes = self.btn_confirm_no = None
        if info:
            a, b, c, d, _ = cards[1]
            self.card = (a, b, c, d)
            g.text((a + n(12), b + n(15)), title, INK, self.f_bold, "lm")
            for k, r in enumerate(rows):
                y = b + n(33) + k * n(17)
                if isinstance(r, str):
                    g.text((a + n(12), y), r, SUB, self.f_text, "lm")
                else:
                    g.text((a + n(12), y), r[0], SUB, self.f_text, "lm")
                    g.text((a + n(90), y), r[1], r[3], self.f_bold, "rm")
                    g.text((c - n(12), y), r[2], SUB, self.f_text, "rm")
            if confirming:
                by2 = d - n(10)
                by1 = by2 - btn_h
                yx1, yx2 = a + n(12), a + n(12) + yes_w
                nx1, nx2 = yx2 + btn_gap, yx2 + btn_gap + no_w
                self.btn_confirm_yes = (yx1, by1, yx2, by2)
                self.btn_confirm_no = (nx1, by1, nx2, by2)
                g.text(((yx1 + yx2) // 2, (by1 + by2) // 2), "Xóa", "white", self.f_bold, "mm")
                g.text(((nx1 + nx2) // 2, (by1 + by2) // 2), "Hủy", INK, self.f_text, "mm")
            else:
                rx2 = c - n(10)
                rx1 = rx2 - rm_w
                ry1 = b + n(6)
                ry2 = ry1 + rm_h
                self.btn_remove = (rx1, ry1, rx2, ry2)
                g.text(((rx1 + rx2) // 2, (ry1 + ry2) // 2), "Xóa", RED, self.f_tiny, "mm")
        ax, ay, aw, ah = self.anchor
        px, py = self._pet_xy()
        # the pill keeps its place when the detail card is wider than it
        right = ax + (n(284) if self.app != "agy" and px - ax < n(260) else aw - n(8))        # stay inside the sidebar when the mascot is there
        x = max(ax - pad + n(6), min(px + n(15) - pad - cw // 2, right - cw - pad))
        y = py - H + pad - n(5)
        if y < ay:
            y = py + n(24)
        self.pop.draw(img, x, y)

    def paint(self):
        if self.anchor and (self.app != "agy" or getattr(self, "btn", None)):
            self.paint_pet()
            if self.open:
                self.paint_pop()

    # ----- popup mouse -----

    @staticmethod
    def _hit(box, x, y):
        return bool(box and box[0] <= x < box[2] and box[1] <= y < box[3])

    def _pick(self, x, y):
        x, y = x - self.pop.box[0], y - self.pop.box[1]
        n, cells = self.n, self.cells()
        if self.hover is not None and self.hover < len(cells):
            i = cells[self.hover][0]
            if getattr(self, "confirm_remove", None) == self._token_at(i):
                if self._hit(self.btn_confirm_yes, x, y):
                    self.remove_account(i)
                    return
                if self._hit(self.btn_confirm_no, x, y):
                    self.cancel_remove()
                    return
                if self._hit(self.card, x, y):
                    return
            elif self._hit(self.btn_remove, x, y):
                self.ask_remove(i)
                return
            elif self._hit(self.card, x, y):
                res = self.results.get(i)
                if self.login:
                    if self.login.idx == i:
                        self.copy_link(None)
                elif i in self.notes or (res and res.state == "out"):
                    self.start_login(i)
                return
        if y >= self.pop.box[3] - n(12) - n(44):
            _, xs, _ = self.layout()
            k = next((k for k, cx in enumerate(xs) if abs(x - n(12) - cx) <= n(18)), None)
            if k is not None:
                self.confirm_remove, self.confirm_error = None, ""
                self.hover = None if k == self.hover else k
                self.paint_pop()

    def copy_link(self, button):
        if self.login and self.login.url:
            self.root.clipboard_clear()
            self.root.clipboard_append(
                self.login.url.replace("prompt=consent&", "prompt=select_account%20consent&"))
            self.copied = time.time() + 2.5
            self.paint()
            self.root.after(2600, self.paint)

    # ----- hooks called by the shared logic -----

    def render(self, i):
        self.paint()

    def render_all(self):
        self.paint()

    def _after_remove(self):
        self.paint()

    def _header(self):
        pass

    def _alert(self):
        if self.target and self.target == u32.GetForegroundWindow() and (self.app != "agy" or getattr(self, "btn", None)):
            self._toggle(True)

    def _moved(self, event):
        pass

    def close(self):
        if getattr(self, "agy", None):
            self.agy.close()
        if self.login:
            q.kill_tree(self.login.proc)
        self.root.destroy()


def main():
    if not q.single_instance():
        return 0
    q.set_dpi_aware()
    root = tk.Tk()
    root.withdraw()
    try:
        attach, accounts = q.load_config()
    except (OSError, ValueError) as exc:
        from tkinter import messagebox
        messagebox.showerror("Sai vặt", f"Kiểm tra accounts.json\n{exc}")
        root.destroy()
        return 2
    popup = Mini(root, accounts, q.load_settings(), attach)
    if len(sys.argv) == 3 and sys.argv[1] == "--startup-link":
        def check_shortcut():
            if os.path.isfile(sys.argv[2]):
                root.after(2000, check_shortcut)
            else:
                popup.close()
        root.after(2000, check_shortcut)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
