# -*- coding: utf-8 -*-
"""
Erciyes Kalem - akıllı tahtalar için ekran kalemi (Windows + Pardus/Linux X11)
- Seçilen pencerenin / alanın üstüne şeffaf yazı katmanı koyar
- Fare tekerleği ve iki parmakla kaydırma ÖNCE kalem uygulamasında yakalanır,
  gecikmesiz olarak alttaki uygulamaya (PDF vb.) iletilir
- Beyaz tahta ayrı bir katmandır, yazılanlar hafızada kalır
"""
import sys, shutil, subprocess, ctypes
from PySide6.QtCore import Qt, QRect, QPointF, QTimer, QEvent, QEventLoop, Signal
from PySide6.QtGui import (QColor, QPainter, QPen, QImage, QGuiApplication,
                           QPainterPath, QEventPoint)
from PySide6.QtWidgets import (QApplication, QWidget, QPushButton, QSlider, QLabel,
                               QHBoxLayout, QVBoxLayout, QDialog, QListWidget,
                               QListWidgetItem, QButtonGroup)

IS_WIN = sys.platform.startswith("win")
APP_NAME = "Erciyes Kalem"
TOUCH_GAIN = 3.0          # iki parmak kaydırma hızı (büyütürseniz daha hızlı kayar)
RESTORE_MS = 120          # kaydırma bittikten kaç ms sonra kalem tekrar devralır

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

    class _RECT(ctypes.Structure):
        _fields_ = [("l", ctypes.c_long), ("t", ctypes.c_long),
                    ("r", ctypes.c_long), ("b", ctypes.c_long)]

    def list_windows():
        res = []
        proto = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

        def cb(h, _):
            if user32.IsWindowVisible(h) and not user32.IsIconic(h):
                n = user32.GetWindowTextLengthW(h)
                if n > 0:
                    buf = ctypes.create_unicode_buffer(n + 1)
                    user32.GetWindowTextW(h, buf, n + 1)
                    t = buf.value
                    if t not in ("Program Manager", "Settings") and APP_NAME not in t:
                        res.append((t, h))
            return True
        user32.EnumWindows(proto(cb), 0)
        return res

    def window_rect(h):
        if not user32.IsWindow(h) or user32.IsIconic(h):
            return None
        r = _RECT()
        if ctypes.windll.dwmapi.DwmGetWindowAttribute(
                h, 9, ctypes.byref(r), ctypes.sizeof(r)) != 0:
            user32.GetWindowRect(h, ctypes.byref(r))
        return QRect(r.l, r.t, r.r - r.l, r.b - r.t)

    def raw_passthrough(widget, on):
        hwnd = int(widget.winId())
        st = _GetLong(hwnd, -20)
        st = (st | 0x20 | 0x80000) if on else (st & ~0x20)
        _SetLong(hwnd, -20, st)

    def wheel(delta120):
        user32.mouse_event(0x0800, 0, 0, int(delta120) & 0xFFFFFFFF, 0)
else:
    _x11 = _xtst = _dpy = None
    try:
        _x11 = ctypes.CDLL("libX11.so.6")
        _xtst = ctypes.CDLL("libXtst.so.6")
        _x11.XOpenDisplay.restype = ctypes.c_void_p
        _x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        _x11.XFlush.argtypes = [ctypes.c_void_p]
        _xtst.XTestFakeButtonEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                               ctypes.c_int, ctypes.c_ulong]
        _dpy = _x11.XOpenDisplay(None)
    except Exception:
        _dpy = None

    def list_windows():
        res = []
        if shutil.which("wmctrl"):
            out = subprocess.run(["wmctrl", "-l"], capture_output=True, text=True).stdout
            for line in out.splitlines():
                p = line.split(None, 3)
                if len(p) == 4 and p[1] != "-1" and APP_NAME not in p[3]:
                    res.append((p[3], p[0]))
        return res

    def window_rect(wid):
        try:
            out = subprocess.run(["wmctrl", "-lG"], capture_output=True, text=True).stdout
            for line in out.splitlines():
                p = line.split(None, 7)
                if len(p) >= 7 and int(p[0], 16) == int(wid, 16):
                    x, y, w, h = map(int, p[2:6])
                    return QRect(x, y, w, h)
        except Exception:
            pass
        return None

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
        QTimer.singleShot(15, lambda: _xwheel(n))   # pencere "geçirgen" olsun diye minik bekleme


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
        self.color = QColor("#e53935")
        self.w = {"pen": 4, "eraser": 30}
        self.area = QRect(0, 0, 800, 600)

        self.drawing = False
        self.scrolling = False
        self.tlast = None
        self.pass_on = False
        self.prev = self.pmid = QPointF()

        self.rt = QTimer(self)
        self.rt.setSingleShot(True)
        self.rt.timeout.connect(self._restore)

    # --- katmanlar -------------------------------------------------------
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

    # --- konum / görünürlük ---------------------------------------------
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

    # --- geçirgenlik (alttaki uygulamaya olay geçirme) -------------------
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
        """Kaydırmayı anında alttaki uygulamaya ilet."""
        if delta120 == 0:
            return
        self.set_pass(True)
        wheel(delta120)
        self.rt.start(RESTORE_MS)

    # --- çizim -----------------------------------------------------------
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

    # --- olaylar ---------------------------------------------------------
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
        if len(pts) >= 2:                       # iki parmak = kaydır
            self.scrolling = True
            self.end()
            cy = sum(p.position().y() for p in pts) / len(pts)
            if self.tlast is not None:
                self.forward_scroll((cy - self.tlast) * TOUCH_GAIN)
            self.tlast = cy
        elif not self.scrolling and len(pts) == 1:   # tek parmak = yaz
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
            p.fillRect(self.rect(), QColor(0, 0, 0, 2))   # tamamen şeffaf olursa Windows tıklamayı geçirir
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
        p.fillRect(self.rect(), QColor(0, 0, 0, 90))
        p.setPen(QPen(QColor("#29b6f6"), 3))
        p.setFont(self.font())
        p.drawText(30, 40, "Kalemin çalışacağı alanı fare/parmakla sürükleyerek çizin")
        if self.a and self.b:
            r = QRect(self.a, self.b).normalized()
            p.fillRect(r, QColor(255, 255, 255, 60))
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
# Pencere seçme penceresi
# ----------------------------------------------------------------------------
class PickDialog(QDialog):
    def __init__(self):
        super().__init__(None, Qt.WindowStaysOnTopHint)
        self.setWindowTitle(APP_NAME + " - Nerede yazacaksınız?")
        self.setMinimumSize(560, 460)
        self.kind = None
        self.handle = None
        lay = QVBoxLayout(self)
        self.info = QLabel("Kalemin çalışacağı pencereyi seçin (örn. PDF / sunu penceresi):")
        lay.addWidget(self.info)
        self.lst = QListWidget()
        lay.addWidget(self.lst)
        row = QHBoxLayout()
        for text, fn in (("Seçili Pencere", self._win), ("Alan Çiz", self._region),
                         ("Tüm Ekran", self._screen), ("Yenile", self._fill)):
            b = QPushButton(text)
            b.setMinimumHeight(48)
            b.clicked.connect(fn)
            row.addWidget(b)
        lay.addLayout(row)
        self._fill()

    def _fill(self):
        self.lst.clear()
        for title, h in list_windows():
            it = QListWidgetItem(title[:100])
            it.setData(Qt.UserRole, h)
            self.lst.addItem(it)
        if self.lst.count() == 0 and not IS_WIN:
            self.info.setText("Pencere listesi için 'wmctrl' gerekli:  sudo apt install wmctrl\n"
                              "(Şimdilik 'Alan Çiz' veya 'Tüm Ekran' kullanabilirsiniz.)")

    def _win(self):
        it = self.lst.currentItem()
        if it:
            self.kind, self.handle, self.title = "window", it.data(Qt.UserRole), it.text()
            self.accept()

    def _region(self):
        self.kind = "region"
        self.accept()

    def _screen(self):
        self.kind = "screen"
        self.accept()


# ----------------------------------------------------------------------------
# Araç çubuğu
# ----------------------------------------------------------------------------
COLORS = [("Siyah", "#111111"), ("Kırmızı", "#e53935"), ("Yeşil", "#2e9d3a"),
          ("Mavi", "#1e63d6"), ("Beyaz", "#ffffff"), ("Sarı", "#fbc02d")]

STYLE = """
#bar{background:#263238;}
QLabel{color:white;font-size:15px;}
QPushButton{background:#455a64;color:white;border:none;border-radius:10px;
            font-size:16px;font-weight:bold;padding:8px 16px;min-height:38px;}
QPushButton:checked{background:#1e88e5;}
QPushButton#kapat{background:#c62828;}
QSlider::groove:horizontal{height:10px;background:#78909c;border-radius:5px;}
QSlider::handle:horizontal{background:#29b6f6;width:30px;margin:-12px 0;border-radius:15px;}
"""


class Toolbar(QWidget):
    def __init__(self, ctl):
        flags = (Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool |
                 Qt.WindowDoesNotAcceptFocus)
        if not IS_WIN:
            flags |= Qt.X11BypassWindowManagerHint
        super().__init__(None, flags)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.ctl = ctl
        self.setObjectName("bar")
        self.setStyleSheet(STYLE)
        self.setAttribute(Qt.WA_StyledBackground, True)
        ov = ctl.overlay

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)
        r1, r2 = QHBoxLayout(), QHBoxLayout()
        root.addLayout(r1)
        root.addLayout(r2)

        # araçlar
        self.tools = {}
        tg = QButtonGroup(self)
        for key, label in (("pen", "Kalem"), ("eraser", "Silgi"), ("mouse", "Fare")):
            b = QPushButton(label)
            b.setCheckable(True)
            tg.addButton(b)
            b.clicked.connect(lambda _=False, k=key: self.pick_tool(k))
            r1.addWidget(b)
            self.tools[key] = b
        self.tools["pen"].setChecked(True)
        r1.addSpacing(14)

        # renkler
        cg = QButtonGroup(self)
        for name, hx in COLORS:
            b = QPushButton()
            b.setFixedSize(46, 46)
            b.setCheckable(True)
            b.setToolTip(name)
            b.setStyleSheet(
                f"QPushButton{{background:{hx};border:3px solid #90a4ae;border-radius:23px;padding:0;min-height:0;}}"
                f"QPushButton:checked{{border:6px solid #29b6f6;}}")
            cg.addButton(b)
            b.clicked.connect(lambda _=False, h=hx: self.pick_color(h))
            r1.addWidget(b)
            if hx == "#e53935":
                b.setChecked(True)
        r1.addStretch()

        # kalınlık sürgüsü
        r2.addWidget(QLabel("Boyut"))
        self.sl = QSlider(Qt.Horizontal)
        self.sl.setRange(1, 80)
        self.sl.setValue(ov.w["pen"])
        self.sl.setMinimumWidth(260)
        self.sl.setMinimumHeight(40)
        self.sl.valueChanged.connect(self.size_changed)
        r2.addWidget(self.sl, 1)
        self.val = QLabel(str(ov.w["pen"]))
        self.val.setMinimumWidth(28)
        r2.addWidget(self.val)
        r2.addSpacing(14)

        b = QPushButton("Temizle")
        b.clicked.connect(ov.clear)
        r2.addWidget(b)
        r2.addSpacing(14)

        mg = QButtonGroup(self)
        self.b_board = QPushButton("Beyaz Tahta")
        self.b_pdf = QPushButton("Derse Dön")
        for bb, m in ((self.b_board, "board"), (self.b_pdf, "pdf")):
            bb.setCheckable(True)
            mg.addButton(bb)
            bb.clicked.connect(lambda _=False, mm=m: ctl.set_mode(mm))
            r2.addWidget(bb)
        self.b_pdf.setChecked(True)
        r2.addSpacing(14)

        b = QPushButton("Pencere")
        b.clicked.connect(ctl.choose)
        r2.addWidget(b)
        b = QPushButton("Kapat")
        b.setObjectName("kapat")
        b.clicked.connect(QApplication.quit)
        r2.addWidget(b)

    def sync(self):
        ov = self.ctl.overlay
        self.tools[ov.tool].setChecked(True)
        (self.b_board if ov.mode == "board" else self.b_pdf).setChecked(True)

    def pick_tool(self, k):
        ov = self.ctl.overlay
        ov.set_tool(k)
        v = ov.w["eraser"] if k == "eraser" else ov.w["pen"]
        self.sl.blockSignals(True)
        self.sl.setValue(v)
        self.sl.blockSignals(False)
        self.val.setText(str(v))

    def pick_color(self, hx):
        ov = self.ctl.overlay
        ov.color = QColor(hx)
        if ov.tool != "pen":
            self.tools["pen"].setChecked(True)
            self.pick_tool("pen")

    def size_changed(self, v):
        ov = self.ctl.overlay
        ov.w["eraser" if ov.tool == "eraser" else "pen"] = v
        self.val.setText(str(v))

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
        self.timer = QTimer()
        self.timer.timeout.connect(self.follow)
        self.timer.start(400)

    def set_mode(self, m):
        ov = self.overlay
        if m == "board" and ov.tool == "mouse":
            self.toolbar.tools["pen"].setChecked(True)
            self.toolbar.pick_tool("pen")
        ov.set_mode(m)
        self.toolbar.sync()
        self.toolbar.raise_()

    def choose(self):
        ov = self.overlay
        was_visible = ov.isVisible()
        ov.hide()
        d = PickDialog()
        if d.exec() != QDialog.Accepted:
            if was_visible:
                ov.show()
                ov._do_pass(ov.pass_on)
            return False
        if d.kind == "window":
            self.target = ("window", d.handle)
        elif d.kind == "screen":
            self.target = ("screen", QGuiApplication.primaryScreen().geometry())
        else:
            picker = RegionPicker()
            loop = QEventLoop()
            res = []
            picker.done.connect(lambda r: (res.append(r), loop.quit()))
            picker.show()
            loop.exec()
            if not res or res[0].isNull():
                return False
            self.target = ("region", res[0])
        self.follow(force=True)
        self.toolbar.raise_()
        return True

    def follow(self, force=False):
        t = self.target
        if not t:
            return
        ov = self.overlay
        if t[0] == "window":
            r = window_rect(t[1])
            if r is None:
                if ov.mode == "pdf":
                    ov.hide()
                return
            r = to_logical(r)
            if ov.mode == "pdf" and (force or ov.area != r or not ov.isVisible()):
                ov.set_area(r)
            elif ov.mode == "board":
                ov.area = r
        else:
            if force or not ov.isVisible():
                ov.set_area(t[1])
        if ov.isVisible():
            self.toolbar.raise_()


def main():
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    ctl = Controller()
    if not ctl.choose():
        return
    tb = ctl.toolbar
    tb.adjustSize()
    g = QGuiApplication.primaryScreen().geometry()
    tb.move(g.center().x() - tb.width() // 2, g.bottom() - tb.height() - 30)
    tb.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
