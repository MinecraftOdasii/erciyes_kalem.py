# -*- coding: utf-8 -*-
"""
Erciyes Kalem v2 - akıllı tahtalar için ekran kalemi (Windows + Pardus/Linux X11)
- Seçilen pencerenin üstünde çalışır; o pencere ÖNDE değilse (Alt+Tab, başka uygulama,
  küçültme, kapatma) kalem ve araç çubuğu kendini gizler, pencereye dönünce geri gelir
- Kaydırma (tekerlek / iki parmak) önce kalemde yakalanır, anında alttaki uygulamaya iletilir
- Beyaz tahta ayrı katman, yazılar hafızada kalır
- Araç çubuğu yatay/dikey, boyutu ayarlanabilir, 6 renk slotu palette ile değiştirilebilir
"""
import sys, os, json, shutil, subprocess, ctypes
from PySide6.QtCore import Qt, QRect, QPointF, QTimer, QEvent, QEventLoop, Signal, QSize
from PySide6.QtGui import (QColor, QPainter, QPen, QImage, QPixmap, QIcon, QGuiApplication,
                           QPainterPath, QEventPoint)
from PySide6.QtWidgets import (QApplication, QWidget, QPushButton, QSlider, QLabel,
                               QHBoxLayout, QVBoxLayout, QGridLayout, QDialog, QListWidget,
                               QListWidgetItem, QButtonGroup, QColorDialog, QListView)

IS_WIN = sys.platform.startswith("win")
APP_NAME = "Erciyes Kalem"
TOUCH_GAIN = 3.0          # iki parmak kaydırma hızı
RESTORE_MS = 120          # kaydırma bitince kalemin tekrar devralma süresi (ms)
CFG_PATH = os.path.join(os.path.expanduser("~"), ".erciyes_kalem.json")
DEFAULT_COLORS = ["#111111", "#e53935", "#2e9d3a", "#1e63d6", "#ffffff", "#fbc02d"]


def load_cfg():
    try:
        with open(CFG_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_cfg(d):
    try:
        with open(CFG_PATH, "w", encoding="utf-8") as f:
            json.dump(d, f)
    except Exception:
        pass


CFG = load_cfg()

# ----------------------------------------------------------------------------
# Platform katmanı
# ----------------------------------------------------------------------------
if IS_WIN:
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    _GetLong = user32.GetWindowLongPtrW
    _GetLong.restype = ctypes.c_ssize_t
    _GetLong.argtypes = [wintypes.HWND, ctypes.c_int]
    _SetLong = user32.SetWindowLongPtrW
    _SetLong.restype = ctypes.c_ssize_t
    _SetLong.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    user32.mouse_event.argtypes = [ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong,
                                   ctypes.c_ulong, ctypes.c_size_t]
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetAncestor.argtypes = [wintypes.HWND, ctypes.c_uint]
    user32.GetAncestor.restype = wintypes.HWND

    class _RECT(ctypes.Structure):
        _fields_ = [("l", ctypes.c_long), ("t", ctypes.c_long),
                    ("r", ctypes.c_long), ("b", ctypes.c_long)]

    def _raw_rect(h):
        r = _RECT()
        if ctypes.windll.dwmapi.DwmGetWindowAttribute(
                h, 9, ctypes.byref(r), ctypes.sizeof(r)) != 0:
            user32.GetWindowRect(h, ctypes.byref(r))
        return r

    def list_windows():
        res = []
        proto = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

        def cb(h, _):
            try:
                if not user32.IsWindowVisible(h) or user32.IsIconic(h):
                    return True
                n = user32.GetWindowTextLengthW(h)
                if n <= 0:
                    return True
                cloaked = ctypes.c_int(0)
                ctypes.windll.dwmapi.DwmGetWindowAttribute(
                    h, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
                if cloaked.value:
                    return True
                ex = _GetLong(h, -20)
                if (ex & 0x80) and not (ex & 0x40000):      # araç penceresi
                    return True
                r = _raw_rect(h)
                if r.r - r.l < 200 or r.b - r.t < 150:
                    return True
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(h, buf, n + 1)
                t = buf.value
                if t not in ("Program Manager", "Settings") and APP_NAME not in t:
                    res.append((t, h))
            except Exception:
                pass
            return True
        user32.EnumWindows(proto(cb), 0)
        return res

    def window_exists(h):
        return bool(user32.IsWindow(h))

    def window_rect(h):
        if not user32.IsWindow(h) or user32.IsIconic(h):
            return None
        r = _raw_rect(h)
        return QRect(r.l, r.t, r.r - r.l, r.b - r.t)

    def is_foreground(h):
        """True: hedef pencere önde. False: değil. None: bilinmiyor."""
        fg = user32.GetForegroundWindow()
        if not fg:
            return None
        if fg == h:
            return True
        return user32.GetAncestor(fg, 3) == h or user32.GetAncestor(fg, 2) == h

    def activate(h):
        try:
            if user32.IsIconic(h):
                user32.ShowWindow(h, 9)
            user32.SetForegroundWindow(h)
        except Exception:
            pass

    def raw_passthrough(widget, on):
        hwnd = int(widget.winId())
        st = _GetLong(hwnd, -20)
        st = (st | 0x20 | 0x80000) if on else (st & ~0x20)
        _SetLong(hwnd, -20, st)

    def wheel(delta120):
        user32.mouse_event(0x0800, 0, 0, int(delta120) & 0xFFFFFFFF, 0)

    class _BIH(ctypes.Structure):
        _fields_ = [("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32),
                    ("biHeight", ctypes.c_int32), ("biPlanes", ctypes.c_uint16),
                    ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32),
                    ("biSizeImage", ctypes.c_uint32), ("biXPelsPerMeter", ctypes.c_int32),
                    ("biYPelsPerMeter", ctypes.c_int32), ("biClrUsed", ctypes.c_uint32),
                    ("biClrImportant", ctypes.c_uint32)]

    def thumbnail(h):
        """Pencerenin küçük resmi (PrintWindow ile). Olmazsa None."""
        try:
            u = ctypes.WinDLL("user32")
            g = ctypes.WinDLL("gdi32")
            vp = ctypes.c_void_p
            u.GetDC.argtypes = [vp]; u.GetDC.restype = vp
            u.ReleaseDC.argtypes = [vp, vp]
            u.PrintWindow.argtypes = [vp, vp, ctypes.c_uint]
            g.CreateCompatibleDC.argtypes = [vp]; g.CreateCompatibleDC.restype = vp
            g.CreateCompatibleBitmap.argtypes = [vp, ctypes.c_int, ctypes.c_int]
            g.CreateCompatibleBitmap.restype = vp
            g.SelectObject.argtypes = [vp, vp]; g.SelectObject.restype = vp
            g.GetDIBits.argtypes = [vp, vp, ctypes.c_uint, ctypes.c_uint, vp, vp, ctypes.c_uint]
            g.DeleteObject.argtypes = [vp]
            g.DeleteDC.argtypes = [vp]
            r = _raw_rect(h)
            w, hh = r.r - r.l, r.b - r.t
            if w <= 0 or hh <= 0 or w * hh > 40_000_000:
                return None
            sdc = u.GetDC(None)
            mdc = g.CreateCompatibleDC(sdc)
            bmp = g.CreateCompatibleBitmap(sdc, w, hh)
            old = g.SelectObject(mdc, bmp)
            u.PrintWindow(h, mdc, 2)
            bi = _BIH()
            bi.biSize = ctypes.sizeof(_BIH)
            bi.biWidth, bi.biHeight = w, -hh
            bi.biPlanes, bi.biBitCount, bi.biCompression = 1, 32, 0
            buf = ctypes.create_string_buffer(w * hh * 4)
            g.GetDIBits(mdc, bmp, 0, hh, buf, ctypes.byref(bi), 0)
            g.SelectObject(mdc, old)
            g.DeleteObject(bmp)
            g.DeleteDC(mdc)
            u.ReleaseDC(None, sdc)
            img = QImage(buf.raw, w, hh, w * 4, QImage.Format.Format_RGB32).copy()
            return img
        except Exception:
            return None
else:
    _x11 = _xtst = _dpy = None
    try:
        _x11 = ctypes.CDLL("libX11.so.6")
        _xtst = ctypes.CDLL("libXtst.so.6")
        c_ulong, c_int, c_long, c_ubyte = (ctypes.c_ulong, ctypes.c_int,
                                           ctypes.c_long, ctypes.c_ubyte)
        P = ctypes.POINTER
        _x11.XOpenDisplay.restype = ctypes.c_void_p
        _x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        _x11.XFlush.argtypes = [ctypes.c_void_p]
        _x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        _x11.XDefaultRootWindow.restype = c_ulong
        _x11.XInternAtom.argtypes = [ctypes.c_void_p, ctypes.c_char_p, c_int]
        _x11.XInternAtom.restype = c_ulong
        _x11.XGetWindowProperty.argtypes = [ctypes.c_void_p, c_ulong, c_ulong, c_long, c_long,
                                            c_int, c_ulong, P(c_ulong), P(c_int), P(c_ulong),
                                            P(c_ulong), P(P(c_ubyte))]
        _x11.XFree.argtypes = [ctypes.c_void_p]
        _xtst.XTestFakeButtonEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                               ctypes.c_int, ctypes.c_ulong]
        _dpy = _x11.XOpenDisplay(None)
    except Exception:
        _dpy = None

    def _wm_lines():
        try:
            out = subprocess.run(["wmctrl", "-lG"], capture_output=True, text=True).stdout
        except Exception:
            return []
        rows = []
        for line in out.splitlines():
            p = line.split(None, 7)
            if len(p) >= 8:
                rows.append(p)
        return rows

    def list_windows():
        res = []
        for p in _wm_lines():
            try:
                if p[1] == "-1" or APP_NAME in p[7]:
                    continue
                if int(p[4]) < 200 or int(p[5]) < 150:
                    continue
                res.append((p[7], p[0]))
            except Exception:
                pass
        return res

    def window_rect(wid):
        for p in _wm_lines():
            try:
                if int(p[0], 16) == int(wid, 16):
                    x, y, w, h = map(int, p[2:6])
                    return QRect(x, y, w, h)
            except Exception:
                pass
        return None

    def window_exists(wid):
        return window_rect(wid) is not None

    def _active_wid():
        try:
            if not _dpy:
                return None
            root = _x11.XDefaultRootWindow(_dpy)
            atom = _x11.XInternAtom(_dpy, b"_NET_ACTIVE_WINDOW", 0)
            t, f, n, a = c_ulong(), c_int(), c_ulong(), c_ulong()
            d = P(c_ubyte)()
            st = _x11.XGetWindowProperty(_dpy, root, atom, 0, 1, 0, 33, ctypes.byref(t),
                                         ctypes.byref(f), ctypes.byref(n), ctypes.byref(a),
                                         ctypes.byref(d))
            if st != 0 or not d or n.value == 0:
                return None
            val = ctypes.cast(d, P(c_ulong))[0]
            _x11.XFree(d)
            return val
        except Exception:
            return None

    def is_foreground(wid):
        a = _active_wid()
        if a is None:
            return None
        return a == int(wid, 16)

    def activate(wid):
        try:
            subprocess.run(["wmctrl", "-ia", wid], capture_output=True)
        except Exception:
            pass

    def raw_passthrough(widget, on):
        h = widget.windowHandle()
        if h is not None:
            h.setFlag(Qt.WindowTransparentForInput, on)

    def _xwheel(n):
        if not _dpy or n == 0:
            return
        b = 4 if n > 0 else 5
        for _ in range(abs(n)):
            _xtst.XTestFakeButtonEvent(_dpy, b, 1, 0)
            _xtst.XTestFakeButtonEvent(_dpy, b, 0, 0)
        _x11.XFlush(_dpy)

    _lin_acc = [0.0]

    def wheel(delta120):
        _lin_acc[0] += delta120 / 120.0
        n = int(_lin_acc[0])
        _lin_acc[0] -= n
        QTimer.singleShot(15, lambda: _xwheel(n))

    def thumbnail(wid):
        try:
            pm = QGuiApplication.primaryScreen().grabWindow(int(wid, 16))
            return pm.toImage() if not pm.isNull() else None
        except Exception:
            return None


def dpr():
    return QGuiApplication.primaryScreen().devicePixelRatio()


def to_logical(r):
    d = dpr()
    return QRect(int(r.x() / d), int(r.y() / d), int(r.width() / d), int(r.height() / d))


# ----------------------------------------------------------------------------
# Yazı katmanı (şeffaf pencere)
# ----------------------------------------------------------------------------
class Overlay(QWidget):
    def __init__(self):
        flags = (Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool |
                 Qt.WindowDoesNotAcceptFocus)
        if not IS_WIN:
            flags |= Qt.X11BypassWindowManagerHint
        super().__init__(None, flags)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_AcceptTouchEvents)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setCursor(Qt.CrossCursor)

        self.virt = QGuiApplication.primaryScreen().virtualGeometry()
        self.layers = {"pdf": self._new_layer(), "board": self._new_layer()}
        self.mode, self.tool = "pdf", "pen"
        cols = CFG.get("colors", DEFAULT_COLORS)
        self.color = QColor(cols[CFG.get("slot", 1) % len(cols)])
        self.w = {"pen": int(CFG.get("pen", 4)), "eraser": int(CFG.get("eraser", 30))}
        self.area = QRect(0, 0, 800, 600)

        self.drawing = False
        self.scrolling = False
        self.tlast = None
        self.pass_on = False
        self.prev = self.pmid = QPointF()

        self.rt = QTimer(self)
        self.rt.setSingleShot(True)
        self.rt.timeout.connect(self._restore)

    def _new_layer(self):
        d = dpr()
        img = QImage(int(self.virt.width() * d), int(self.virt.height() * d),
                     QImage.Format.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(d)
        img.fill(Qt.GlobalColor.transparent)
        return img

    def clear(self):
        self.layers[self.mode].fill(Qt.GlobalColor.transparent)
        self.update()

    def offset(self):
        return self.geometry().topLeft() - self.virt.topLeft()

    def set_area(self, r):
        self.area = r
        self._apply()

    def _apply(self):
        if self.mode == "board":
            scr = QGuiApplication.screenAt(self.area.center()) or QGuiApplication.primaryScreen()
            g = scr.geometry()
        else:
            g = self.area
        if self.geometry() != g:
            self.setGeometry(g)
        if not self.isVisible():
            self.show()
            self._do_pass(self.pass_on)

    def set_mode(self, m):
        self.mode = m
        self._apply()
        self.update()

    def set_tool(self, t):
        self.tool = t
        self.set_pass(t == "mouse")

    def _do_pass(self, on):
        try:
            raw_passthrough(self, on)
        except Exception:
            pass

    def set_pass(self, on):
        self.pass_on = on
        if self.isVisible():
            self._do_pass(on)

    def _restore(self):
        self.scrolling = False
        self.tlast = None
        if self.tool != "mouse":
            self.set_pass(False)

    def forward_scroll(self, delta120):
        if delta120 == 0:
            return
        self.set_pass(True)
        wheel(delta120)
        self.rt.start(RESTORE_MS)

    def _lp(self, pos):
        o = self.offset()
        return QPointF(pos.x() + o.x(), pos.y() + o.y())

    def _paint_path(self, path):
        layer = self.layers[self.mode]
        p = QPainter(layer)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.tool == "eraser":
            p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
            pen = QPen(Qt.GlobalColor.black, self.w["eraser"])
            m = self.w["eraser"] + 4
        else:
            pen = QPen(self.color, self.w["pen"])
            m = self.w["pen"] + 4
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.drawPath(path)
        p.end()
        o = self.offset()
        r = path.boundingRect().adjusted(-m, -m, m, m).toAlignedRect().translated(-o)
        self.update(r)

    def begin(self, pos):
        self.drawing = True
        p = self._lp(pos)
        self.prev = self.pmid = p
        path = QPainterPath(p)
        path.lineTo(p.x() + 0.01, p.y())
        self._paint_path(path)

    def move(self, pos):
        if not self.drawing:
            return
        p = self._lp(pos)
        mid = (self.prev + p) / 2
        path = QPainterPath(self.pmid)
        path.quadTo(self.prev, mid)
        self._paint_path(path)
        self.pmid, self.prev = mid, p

    def end(self):
        if not self.drawing:
            return
        path = QPainterPath(self.pmid)
        path.lineTo(self.prev)
        self._paint_path(path)
        self.drawing = False

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and not self.scrolling:
            self.begin(e.position())

    def mouseMoveEvent(self, e):
        if e.buttons() & Qt.LeftButton:
            self.move(e.position())

    def mouseReleaseEvent(self, e):
        self.end()

    def wheelEvent(self, e):
        self.forward_scroll(e.angleDelta().y())
        e.accept()

    def event(self, e):
        t = e.type()
        if t in (QEvent.Type.TouchBegin, QEvent.Type.TouchUpdate, QEvent.Type.TouchEnd,
                 QEvent.Type.TouchCancel):
            self._touch(e)
            e.accept()
            return True
        return super().event(e)

    def _touch(self, e):
        pts = e.points()
        all_up = all(p.state() == QEventPoint.State.Released for p in pts)
        if e.type() in (QEvent.Type.TouchEnd, QEvent.Type.TouchCancel) or all_up:
            self.end()
            self.scrolling = False
            self.tlast = None
            return
        if len(pts) >= 2:
            self.scrolling = True
            self.end()
            cy = sum(p.position().y() for p in pts) / len(pts)
            if self.tlast is not None:
                self.forward_scroll((cy - self.tlast) * TOUCH_GAIN)
            self.tlast = cy
        elif not self.scrolling and len(pts) == 1:
            p = pts[0]
            if p.state() == QEventPoint.State.Pressed:
                self.begin(p.position())
            else:
                self.move(p.position())

    def paintEvent(self, e):
        p = QPainter(self)
        o = self.offset()
        if self.mode == "board":
            p.fillRect(self.rect(), Qt.GlobalColor.white)
        else:
            p.fillRect(self.rect(), QColor(0, 0, 0, 2))
        p.drawImage(-o.x(), -o.y(), self.layers[self.mode])


# ----------------------------------------------------------------------------
# Alan seçici
# ----------------------------------------------------------------------------
class RegionPicker(QWidget):
    done = Signal(QRect)

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setCursor(Qt.CrossCursor)
        self.setGeometry(QGuiApplication.primaryScreen().virtualGeometry())
        self.a = self.b = None

    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(0, 0, 0, 110))
        p.setPen(QPen(QColor("#ffffff"), 2))
        f = self.font()
        f.setPointSize(22)
        p.setFont(f)
        p.drawText(40, 70, "Kalemin çalışacağı alanı parmakla/fareyle sürükleyerek çizin")
        if self.a and self.b:
            r = QRect(self.a, self.b).normalized()
            p.fillRect(r, QColor(255, 255, 255, 70))
            p.setPen(QPen(QColor("#29b6f6"), 4))
            p.drawRect(r)

    def mousePressEvent(self, e):
        self.a = self.b = e.position().toPoint()

    def mouseMoveEvent(self, e):
        self.b = e.position().toPoint()
        self.update()

    def mouseReleaseEvent(self, e):
        r = QRect(self.a, e.position().toPoint()).normalized()
        self.hide()
        if r.width() > 40 and r.height() > 40:
            self.done.emit(r.translated(self.geometry().topLeft()))
        else:
            self.done.emit(QRect())


# ----------------------------------------------------------------------------
# Başlangıç ekranı: pencere kartları
# ----------------------------------------------------------------------------
DLG_STYLE = """
QDialog{background:#1c262b;}
QLabel#baslik{color:white;font-size:30px;font-weight:bold;}
QLabel#alt{color:#b0bec5;font-size:16px;}
QListWidget{background:#263238;border:none;border-radius:14px;color:white;font-size:14px;outline:none;}
QListWidget::item{background:#37474f;border-radius:12px;margin:6px;padding:8px;}
QListWidget::item:hover{background:#455a64;}
QListWidget::item:selected{background:#1e88e5;color:white;}
QPushButton{background:#455a64;color:white;border:none;border-radius:12px;
            font-size:18px;font-weight:bold;padding:12px 22px;min-height:44px;}
QPushButton:hover{background:#546e7a;}
QPushButton#iptal{background:#c62828;}
"""


class PickDialog(QDialog):
    def __init__(self):
        super().__init__(None, Qt.WindowStaysOnTopHint | Qt.WindowTitleHint |
                         Qt.WindowCloseButtonHint)
        self.setWindowTitle(APP_NAME)
        self.setStyleSheet(DLG_STYLE)
        g = QGuiApplication.primaryScreen().availableGeometry()
        self.resize(int(g.width() * 0.72), int(g.height() * 0.78))
        self.kind = None
        self.handle = None
        self.title = ""
        self.TW, self.TH = 260, 160

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(12)
        t = QLabel(APP_NAME)
        t.setObjectName("baslik")
        lay.addWidget(t)
        s = QLabel("Kalemin çalışacağı pencereye dokunun. Kalem sadece o pencere öndeyken "
                   "görünür; başka pencereye geçince kendini gizler.")
        s.setObjectName("alt")
        s.setWordWrap(True)
        lay.addWidget(s)

        self.lst = QListWidget()
        self.lst.setViewMode(QListView.ViewMode.IconMode)
        self.lst.setResizeMode(QListView.ResizeMode.Adjust)
        self.lst.setMovement(QListView.Movement.Static)
        self.lst.setIconSize(QSize(self.TW, self.TH))
        self.lst.setGridSize(QSize(self.TW + 44, self.TH + 78))
        self.lst.setWordWrap(True)
        self.lst.setUniformItemSizes(True)
        self.lst.setSpacing(4)
        self.lst.itemClicked.connect(self._win)
        lay.addWidget(self.lst, 1)

        row = QHBoxLayout()
        row.setSpacing(12)
        for text, fn, name in (("Alan Çiz", self._region, ""), ("Tüm Ekran", self._screen, ""),
                               ("Yenile", self._fill, "")):
            b = QPushButton(text)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch()
        b = QPushButton("İptal")
        b.setObjectName("iptal")
        b.clicked.connect(self.reject)
        row.addWidget(b)
        lay.addLayout(row)
        QTimer.singleShot(50, self._fill)

    def _placeholder(self):
        pm = QPixmap(self.TW, self.TH)
        pm.fill(QColor("#546e7a"))
        return QIcon(pm)

    def _fill(self):
        self.lst.clear()
        self._queue = []
        wins = list_windows()
        for title, h in wins:
            it = QListWidgetItem(self._placeholder(), (title if len(title) < 46 else title[:44] + "…"))
            it.setData(Qt.UserRole, h)
            it.setData(Qt.UserRole + 1, title)
            it.setSizeHint(QSize(self.TW + 36, self.TH + 70))
            self.lst.addItem(it)
            self._queue.append(it)
        if not wins and not IS_WIN:
            it = QListWidgetItem("Pencere listesi için 'wmctrl' kurun:\nsudo apt install wmctrl")
            it.setFlags(Qt.NoItemFlags)
            self.lst.addItem(it)
        QTimer.singleShot(30, self._next_thumb)

    def _next_thumb(self):
        if not self._queue or not self.isVisible():
            return
        it = self._queue.pop(0)
        try:
            img = thumbnail(it.data(Qt.UserRole))
            if img is not None and not img.isNull():
                sc = img.scaled(self.TW, self.TH, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                pm = QPixmap(self.TW, self.TH)
                pm.fill(QColor("#263238"))
                p = QPainter(pm)
                p.drawImage((self.TW - sc.width()) // 2, (self.TH - sc.height()) // 2, sc)
                p.end()
                it.setIcon(QIcon(pm))
        except Exception:
            pass
        QTimer.singleShot(10, self._next_thumb)

    def _win(self, it):
        h = it.data(Qt.UserRole)
        if h is not None:
            self.kind, self.handle, self.title = "window", h, it.data(Qt.UserRole + 1)
            self.accept()

    def _region(self):
        self.kind = "region"
        self.accept()

    def _screen(self):
        self.kind = "screen"
        self.accept()


# ----------------------------------------------------------------------------
# Renk paleti
# ----------------------------------------------------------------------------
class ColorPicker(QDialog):
    def __init__(self, initial):
        super().__init__(None, Qt.WindowStaysOnTopHint | Qt.WindowTitleHint |
                         Qt.WindowCloseButtonHint)
        self.setWindowTitle("Rengi seçin")
        self.setStyleSheet(DLG_STYLE)
        self.chosen = None
        self.initial = QColor(initial)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lab = QLabel("Seçili renk yuvası için yeni renk seçin")
        lab.setObjectName("alt")
        lay.addWidget(lab)
        grid = QGridLayout()
        grid.setSpacing(6)
        cols = [QColor.fromHsl(0, 0, int(l)) for l in
                (0, 25, 50, 75, 100, 125, 150, 175, 200, 220, 238, 255)]
        for L in (70, 105, 140, 175, 210):
            for hue in range(0, 360, 30):
                cols.append(QColor.fromHsl(hue, 255, L))
        for i, c in enumerate(cols):
            b = QPushButton()
            b.setFixedSize(58, 58)
            b.setStyleSheet(f"QPushButton{{background:{c.name()};border:2px solid #90a4ae;"
                            f"border-radius:12px;padding:0;min-height:54px;min-width:54px;}}")
            b.clicked.connect(lambda _=False, hx=c.name(): self._pick(hx))
            grid.addWidget(b, i // 12, i % 12)
        lay.addLayout(grid)
        row = QHBoxLayout()
        b = QPushButton("Daha fazla renk…")
        b.clicked.connect(self._more)
        row.addWidget(b)
        row.addStretch()
        b = QPushButton("İptal")
        b.setObjectName("iptal")
        b.clicked.connect(self.reject)
        row.addWidget(b)
        lay.addLayout(row)

    def _pick(self, hx):
        self.chosen = hx
        self.accept()

    def _more(self):
        c = QColorDialog.getColor(self.initial, self, "Renk seçin")
        if c.isValid():
            self._pick(c.name())


# ----------------------------------------------------------------------------
# Araç çubuğu
# ----------------------------------------------------------------------------
def make_style(s):
    f, pad, minh, rad = int(16 * s), int(8 * s), int(38 * s), int(10 * s)
    gh = int(30 * s)
    return f"""
#bar{{background:#263238;}}
QLabel{{color:white;font-size:{f}px;}}
QLabel#hdr{{color:#90caf9;font-weight:bold;}}
QPushButton{{background:#455a64;color:white;border:none;border-radius:{rad}px;
            font-size:{f}px;font-weight:bold;padding:{pad}px {int(14 * s)}px;min-height:{minh}px;}}
QPushButton:checked{{background:#1e88e5;}}
QPushButton#kapat{{background:#c62828;}}
QSlider::groove:horizontal{{height:{int(10 * s)}px;background:#78909c;border-radius:{int(5 * s)}px;}}
QSlider::handle:horizontal{{background:#29b6f6;width:{gh}px;margin:-{int(12 * s)}px 0;border-radius:{gh // 2}px;}}
"""


class Toolbar(QWidget):
    def __init__(self, ctl):
        flags = (Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool |
                 Qt.WindowDoesNotAcceptFocus)
        if not IS_WIN:
            flags |= Qt.X11BypassWindowManagerHint
        super().__init__(None, flags)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setObjectName("bar")
        self.ctl = ctl
        ov = ctl.overlay
        self.scale = float(CFG.get("scale", 1.0))
        self.orient = CFG.get("orient", "h")
        self.colors = list(CFG.get("colors", DEFAULT_COLORS))
        self.slot = int(CFG.get("slot", 1)) % len(self.colors)

        self.hdr = QLabel("≡  Erciyes Kalem  (tutup sürükleyin)")
        self.hdr.setObjectName("hdr")

        # araçlar
        self.tools = {}
        tg = QButtonGroup(self)
        for key, label in (("pen", "Kalem"), ("eraser", "Silgi"), ("mouse", "Fare")):
            b = QPushButton(label)
            b.setCheckable(True)
            tg.addButton(b)
            b.clicked.connect(lambda _=False, k=key: self.pick_tool(k))
            self.tools[key] = b
        self.tools["pen"].setChecked(True)

        # renk slotları
        self.cbtn = []
        cg = QButtonGroup(self)
        for i in range(len(self.colors)):
            b = QPushButton()
            b.setCheckable(True)
            cg.addButton(b)
            b.clicked.connect(lambda _=False, k=i: self.pick_slot(k))
            self.cbtn.append(b)
        self.cbtn[self.slot].setChecked(True)
        self.bpal = QPushButton()
        self.bpal.setToolTip("Seçili renk yuvasını palette değiştir")
        self.bpal.clicked.connect(self.edit_slot)

        # boyut
        self.lsize = QLabel("Boyut")
        self.sl = QSlider(Qt.Horizontal)
        self.sl.setRange(1, 80)
        self.sl.setValue(ov.w["pen"])
        self.sl.valueChanged.connect(self.size_changed)
        self.val = QLabel(str(ov.w["pen"]))

        # eylemler
        self.bclear = QPushButton("Temizle")
        self.bclear.clicked.connect(ov.clear)
        mg = QButtonGroup(self)
        self.b_board = QPushButton("Beyaz Tahta")
        self.b_pdf = QPushButton("Derse Dön")
        for bb, m in ((self.b_board, "board"), (self.b_pdf, "pdf")):
            bb.setCheckable(True)
            mg.addButton(bb)
            bb.clicked.connect(lambda _=False, mm=m: ctl.set_mode(mm))
        self.b_pdf.setChecked(True)
        self.bset = QPushButton("Ayarlar ▾")
        self.bset.setCheckable(True)
        self.bset.toggled.connect(self.toggle_panel)
        self.bclose = QPushButton("Kapat")
        self.bclose.setObjectName("kapat")
        self.bclose.clicked.connect(QApplication.quit)

        # ayarlar sekmesi
        self.panel = QWidget()
        pl = QGridLayout(self.panel)
        pl.setContentsMargins(0, 6, 0, 0)
        pl.setSpacing(8)
        pl.addWidget(QLabel("Arayüz boyutu"), 0, 0)
        self.ssl = QSlider(Qt.Horizontal)
        self.ssl.setRange(50, 250)
        self.ssl.setValue(int(self.scale * 100))
        self.ssl.valueChanged.connect(self.scale_changed)
        self.ssl.sliderReleased.connect(self.apply_scale)
        pl.addWidget(self.ssl, 0, 1)
        self.sval = QLabel("%d%%" % int(self.scale * 100))
        pl.addWidget(self.sval, 0, 2)
        pl.addWidget(QLabel("Yerleşim"), 1, 0)
        og = QButtonGroup(self)
        self.bh = QPushButton("Yatay")
        self.bv = QPushButton("Dikey")
        for bb, o in ((self.bh, "h"), (self.bv, "v")):
            bb.setCheckable(True)
            og.addButton(bb)
            bb.clicked.connect(lambda _=False, oo=o: self.set_orient(oo))
        (self.bh if self.orient == "h" else self.bv).setChecked(True)
        pl.addWidget(self.bh, 1, 1)
        pl.addWidget(self.bv, 1, 2)
        self.bwin = QPushButton("Pencere Değiştir")
        self.bwin.clicked.connect(ctl.choose)
        pl.addWidget(self.bwin, 2, 0, 1, 2)
        self.breset = QPushButton("Renkleri Sıfırla")
        self.breset.clicked.connect(self.reset_colors)
        pl.addWidget(self.breset, 2, 2)
        self.panel.hide()

        self.root = QVBoxLayout(self)
        self.root.setSizeConstraint(QVBoxLayout.SizeConstraint.SetFixedSize)
        self.arrange()
        self.apply_scale()
        ov.color = QColor(self.colors[self.slot])

    # --- yerleşim --------------------------------------------------------
    def _clear(self, lay):
        while lay.count():
            it = lay.takeAt(0)
            if it.layout():
                self._clear(it.layout())
                it.layout().deleteLater()

    def arrange(self):
        self._clear(self.root)
        r = self.root
        r.setContentsMargins(12, 8, 12, 10)
        r.setSpacing(8)
        r.addWidget(self.hdr)
        if self.orient == "h":
            r1, r2 = QHBoxLayout(), QHBoxLayout()
            for b in self.tools.values():
                r1.addWidget(b)
            r1.addSpacing(12)
            for b in self.cbtn:
                r1.addWidget(b)
            r1.addWidget(self.bpal)
            r1.addStretch()
            r2.addWidget(self.lsize)
            r2.addWidget(self.sl, 1)
            r2.addWidget(self.val)
            r2.addSpacing(10)
            for b in (self.bclear, self.b_board, self.b_pdf, self.bset, self.bclose):
                r2.addWidget(b)
            r.addLayout(r1)
            r.addLayout(r2)
        else:
            g = QGridLayout()
            g.setSpacing(8)
            tl = list(self.tools.values())
            g.addWidget(tl[0], 0, 0)
            g.addWidget(tl[1], 0, 1)
            g.addWidget(tl[2], 1, 0)
            g.addWidget(self.bclear, 1, 1)
            r.addLayout(g)
            cg = QGridLayout()
            cg.setSpacing(8)
            for i, b in enumerate(self.cbtn + [self.bpal]):
                cg.addWidget(b, i // 4, i % 4)
            r.addLayout(cg)
            r2 = QHBoxLayout()
            r2.addWidget(self.lsize)
            r2.addStretch()
            r2.addWidget(self.val)
            r.addLayout(r2)
            r.addWidget(self.sl)
            g2 = QGridLayout()
            g2.setSpacing(8)
            g2.addWidget(self.b_board, 0, 0)
            g2.addWidget(self.b_pdf, 0, 1)
            g2.addWidget(self.bset, 1, 0)
            g2.addWidget(self.bclose, 1, 1)
            r.addLayout(g2)
        r.addWidget(self.panel)
        self.sl.setMinimumWidth(int((260 if self.orient == "h" else 220) * self.scale))
        self.adjustSize()

    def set_orient(self, o):
        self.orient = o
        self.arrange()
        self.save()
        self.place_default()

    def toggle_panel(self, on):
        self.panel.setVisible(on)
        self.bset.setText("Ayarlar ▴" if on else "Ayarlar ▾")
        self.adjustSize()
        self.clamp()

    # --- ölçek -----------------------------------------------------------
    def scale_changed(self, v):
        self.sval.setText("%d%%" % v)
        if not self.ssl.isSliderDown():
            self.apply_scale()

    def apply_scale(self):
        self.scale = self.ssl.value() / 100.0
        s = self.scale
        self.setStyleSheet(make_style(s))
        size = int(46 * s)
        for b, hx in zip(self.cbtn, self.colors):
            b.setFixedSize(size, size)
            self.style_color(b, hx, size)
        self.bpal.setFixedSize(size, size)
        self.bpal.setStyleSheet(
            f"QPushButton{{border:3px solid #cfd8dc;border-radius:{size // 2}px;padding:0;min-height:{size - 6}px;min-width:{size - 6}px;"
            "background:qconicalgradient(cx:0.5,cy:0.5,angle:0,stop:0 #ff0000,stop:0.17 #ffff00,"
            "stop:0.33 #00ff00,stop:0.5 #00ffff,stop:0.67 #0000ff,stop:0.83 #ff00ff,stop:1 #ff0000);}")
        self.sl.setMinimumHeight(int(40 * s))
        self.ssl.setMinimumHeight(int(40 * s))
        self.sl.setMinimumWidth(int((260 if self.orient == "h" else 220) * s))
        self.ssl.setMinimumWidth(int(200 * s))
        self.adjustSize()
        self.clamp()
        self.save()

    def style_color(self, b, hx, size):
        m = max(1, size - 8)
        b.setStyleSheet(
            f"QPushButton{{background:{hx};border:4px solid #90a4ae;border-radius:{size // 2}px;"
            f"padding:0;min-height:{m}px;min-width:{m}px;}}"
            f"QPushButton:checked{{border:4px solid #29b6f6;}}")

    # --- renkler / araçlar ----------------------------------------------
    def pick_slot(self, i):
        self.slot = i
        ov = self.ctl.overlay
        ov.color = QColor(self.colors[i])
        if ov.tool != "pen":
            self.tools["pen"].setChecked(True)
            self.pick_tool("pen")
        self.save()

    def edit_slot(self):
        d = ColorPicker(self.colors[self.slot])
        ok = d.exec() == QDialog.Accepted
        self.ctl.reactivate()
        if ok and d.chosen:
            self.colors[self.slot] = d.chosen
            self.style_color(self.cbtn[self.slot], d.chosen, self.cbtn[self.slot].width())
            self.pick_slot(self.slot)
            self.cbtn[self.slot].setChecked(True)

    def reset_colors(self):
        self.colors = list(DEFAULT_COLORS)
        self.apply_scale()
        self.pick_slot(self.slot)

    def pick_tool(self, k):
        ov = self.ctl.overlay
        ov.set_tool(k)
        v = ov.w["eraser"] if k == "eraser" else ov.w["pen"]
        self.sl.blockSignals(True)
        self.sl.setValue(v)
        self.sl.blockSignals(False)
        self.val.setText(str(v))

    def size_changed(self, v):
        ov = self.ctl.overlay
        ov.w["eraser" if ov.tool == "eraser" else "pen"] = v
        self.val.setText(str(v))
        self.save()

    def sync(self):
        ov = self.ctl.overlay
        self.tools[ov.tool].setChecked(True)
        (self.b_board if ov.mode == "board" else self.b_pdf).setChecked(True)

    def save(self):
        ov = self.ctl.overlay
        CFG.update({"colors": self.colors, "slot": self.slot, "scale": self.scale,
                    "orient": self.orient, "pen": ov.w["pen"], "eraser": ov.w["eraser"]})
        save_cfg(CFG)

    # --- konum -----------------------------------------------------------
    def clamp(self):
        g = QGuiApplication.primaryScreen().availableGeometry()
        x = min(max(self.x(), g.left()), max(g.left(), g.right() - self.width()))
        y = min(max(self.y(), g.top()), max(g.top(), g.bottom() - self.height()))
        if (x, y) != (self.x(), self.y()):
            self.move(x, y)

    def place_default(self):
        g = QGuiApplication.primaryScreen().availableGeometry()
        if self.orient == "h":
            self.move(g.center().x() - self.width() // 2, g.bottom() - self.height() - 24)
        else:
            self.move(g.right() - self.width() - 24, g.center().y() - self.height() // 2)

    def mousePressEvent(self, e):
        self._d = e.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, e):
        if e.buttons() & Qt.LeftButton:
            self.move(e.globalPosition().toPoint() - self._d)


# ----------------------------------------------------------------------------
# Denetleyici
# ----------------------------------------------------------------------------
class Controller:
    def __init__(self):
        self.overlay = Overlay()
        self.toolbar = Toolbar(self)
        self.target = None      # ("window", handle) | ("region", rect) | ("screen", rect)
        self.picking = False
        self.timer = QTimer()
        self.timer.timeout.connect(self.follow)
        self.timer.start(250)

    def reactivate(self):
        """Dialog kapanınca odağı hedef pencereye geri ver."""
        if self.target and self.target[0] == "window":
            activate(self.target[1])
            QTimer.singleShot(150, lambda: self.follow(force=True))

    def set_mode(self, m):
        ov = self.overlay
        if m == "board" and ov.tool == "mouse":
            self.toolbar.tools["pen"].setChecked(True)
            self.toolbar.pick_tool("pen")
        ov.set_mode(m)
        self.toolbar.sync()
        self.toolbar.raise_()

    def choose(self):
        self.picking = True
        ov = self.overlay
        ov.hide()
        ok = False
        try:
            d = PickDialog()
            if d.exec() == QDialog.Accepted:
                if d.kind == "window":
                    self.target = ("window", d.handle)
                    activate(d.handle)
                    ok = True
                elif d.kind == "screen":
                    self.target = ("screen", QGuiApplication.primaryScreen().geometry())
                    ok = True
                else:
                    picker = RegionPicker()
                    loop = QEventLoop()
                    res = []
                    picker.done.connect(lambda r: (res.append(r), loop.quit()))
                    picker.show()
                    loop.exec()
                    if res and not res[0].isNull():
                        self.target = ("region", res[0])
                        ok = True
        finally:
            self.picking = False
        if self.target:
            QTimer.singleShot(250 if ok else 0, lambda: self.follow(force=True))
        return ok

    def target_lost(self):
        self.overlay.hide()
        self.toolbar.hide()
        self.target = None
        if not self.choose():
            self.toolbar.show()      # iptal edilirse en azından araç çubuğu kalsın

    def follow(self, force=False):
        if self.picking or not self.target:
            return
        t = self.target
        ov, tb = self.overlay, self.toolbar
        if t[0] == "window":
            if not window_exists(t[1]):
                self.target_lost()
                return
            r = window_rect(t[1])
            if r is not None:
                r = to_logical(r)
            ours = QApplication.activeWindow() is not None
            fg = is_foreground(t[1])
            if ov.mode == "board":
                if r is not None:
                    ov.area = r
                if not ov.isVisible():
                    ov._apply()
            else:
                ok = r is not None and (fg is not False or ours)
                if not ok:
                    if ov.isVisible():
                        ov.hide()
                    if tb.isVisible():
                        tb.hide()
                    return
                if force or ov.area != r or not ov.isVisible():
                    ov.set_area(r)
        else:
            if force or not ov.isVisible():
                ov.set_area(t[1])
        if not tb.isVisible():
            tb.show()
        tb.raise_()


def main():
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setQuitOnLastWindowClosed(False)
    ctl = Controller()
    ctl.toolbar.place_default()
    if not ctl.choose():
        return
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
