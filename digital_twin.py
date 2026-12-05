# -*- coding: utf-8 -*-
"""
==============================================================================
DİJİTAL İKİZ PANELİ (DigitalTwinWidget)
==============================================================================
Kamerada algılanan her kişiyi, sağ panelde perspektifli bir "saha" üzerinde
holografik bir silüet olarak canlandırır.

  - Baretli kişi   : yeşil silüet + başında sarı baret
  - Baretsiz kişi  : kırmızı silüet, baret yok, nabız gibi atan uyarı halkası
  - Bekleme        : gri, yarı saydam silüet + üzerinden geçen tarama çizgisi
  - Baret takılınca: baret yukarıdan inip kafaya oturur (zıplamalı animasyon)
  - Baret çıkarılınca: baret yukarı kalkıp kaybolur

Konum: Kişinin kameradaki kutusunun yatay merkezi sahnedeki sağ/sol konumunu,
kutu yüksekliği ise kameraya uzaklığını (derinlik) belirler. Böylece kamera
önündeki dizilim sağ panelde 2.5D olarak yeniden oluşturulur.

Bu sınıf yalnızca çizimden sorumludur (Single Responsibility). Veriyi
`update_people()` slotu ile alır; algılama koduna bağımlılığı yoktur.
==============================================================================
"""

import math

from PyQt5.QtCore import Qt, QTimer, QElapsedTimer, QPointF, QRectF, QEasingCurve, pyqtSlot
from PyQt5.QtGui import (
    QPainter, QPainterPath, QColor, QPen, QBrush, QFont,
    QLinearGradient, QRadialGradient,
)
from PyQt5.QtWidgets import QWidget, QSizePolicy

# ------------------------------------------------------------------------------
# Renk paleti (ana arayüzdeki koyu endüstriyel tema ile uyumlu)
# ------------------------------------------------------------------------------
C_BG_TOP = QColor(8, 15, 30)
C_BG_BOTTOM = QColor(15, 23, 42)
C_GRID = QColor(56, 189, 248)        # camgöbeği ızgara
C_TEXT = QColor(226, 232, 240)
C_MUTED = QColor(148, 163, 184)
C_SAFE = QColor(34, 197, 94)         # baretli
C_DANGER = QColor(239, 68, 68)       # baretsiz
C_PENDING = QColor(148, 163, 184)    # bekleme
C_HELMET = QColor(250, 204, 21)      # baret sarısı

STATE_COLORS = {'helmet': C_SAFE, 'head': C_DANGER, 'pending': C_PENDING}
STATE_LABELS = {'helmet': 'BARETLİ', 'head': 'BARETSİZ', 'pending': 'TARANIYOR'}

FIGURE_HEIGHT = 200.0     # silüetin referans yüksekliği (piksel, ölçek 1.0'da)
HELMET_DROP_MS = 900      # baret takma animasyon süresi
HELMET_LIFT_MS = 500      # baret çıkarma animasyon süresi
FADE_MS = 400             # kişi belirme / kaybolma süresi
MISSING_GRACE_MS = 600    # veri gelmezse kişinin sahnede kalma süresi


def _with_alpha(color: QColor, alpha: int) -> QColor:
    c = QColor(color)
    c.setAlpha(max(0, min(255, int(alpha))))
    return c


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _clamp(v: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, v))


class _Avatar:
    """Sahnedeki tek bir kişinin animasyon durumu."""

    def __init__(self, person_id: int, now_ms: int):
        self.id = person_id
        self.state = 'pending'
        self.x = 0.5           # 0 (sol) .. 1 (sağ)
        self.depth = 0.5       # 0 (uzak) .. 1 (yakın)
        self.target_x = 0.5
        self.target_depth = 0.5
        self.appear_ms = now_ms
        self.last_seen_ms = now_ms
        self.leaving_since = None
        # Baret animasyonu: 0 = kafada yok, 1 = kafada
        self.helmet_from = 0.0
        self.helmet_to = 0.0
        self.helmet_anim_start = now_ms
        self.helmet_anim_ms = HELMET_DROP_MS

    def set_state(self, state: str, now_ms: int):
        if state == self.state:
            return
        target = 1.0 if state == 'helmet' else 0.0
        current = self.helmet_progress(now_ms)
        if target != self.helmet_to:
            self.helmet_from = current
            self.helmet_to = target
            self.helmet_anim_start = now_ms
            self.helmet_anim_ms = HELMET_DROP_MS if target == 1.0 else HELMET_LIFT_MS
        self.state = state

    def helmet_progress(self, now_ms: int) -> float:
        t = _clamp((now_ms - self.helmet_anim_start) / float(self.helmet_anim_ms))
        return _lerp(self.helmet_from, self.helmet_to, t)

    def helmet_anim_t(self, now_ms: int) -> float:
        return _clamp((now_ms - self.helmet_anim_start) / float(self.helmet_anim_ms))

    def opacity(self, now_ms: int) -> float:
        fade_in = _clamp((now_ms - self.appear_ms) / float(FADE_MS))
        if self.leaving_since is None:
            return fade_in
        fade_out = 1.0 - _clamp((now_ms - self.leaving_since) / float(FADE_MS))
        return min(fade_in, fade_out)


class DigitalTwinWidget(QWidget):
    """Algılanan kişileri 2.5D holografik silüetlerle gösteren panel."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMinimumSize(320, 360)
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)

        self._avatars = {}
        self._clock = QElapsedTimer()
        self._clock.start()
        self._drop_ease = QEasingCurve(QEasingCurve.OutBounce)
        self._lift_ease = QEasingCurve(QEasingCurve.InBack)

        self._figure = self._build_figure_path()

        # Veri saniyede ~30 kez gelse de animasyon kendi saatine göre akar
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(33)

    # ------------------------------------------------------------------
    # Dış arayüz (slotlar)
    # ------------------------------------------------------------------
    @pyqtSlot(list)
    def update_people(self, people: list):
        """
        people: [{'id': int, 'state': 'helmet'|'head'|'pending',
                  'box': (x1, y1, x2, y2), 'frame_w': int, 'frame_h': int}, ...]
        """
        now = self._clock.elapsed()
        seen = set()
        for p in people:
            pid = int(p['id'])
            seen.add(pid)
            x1, y1, x2, y2 = p['box']
            fw = max(1, int(p.get('frame_w', 640)))
            fh = max(1, int(p.get('frame_h', 480)))

            avatar = self._avatars.get(pid)
            if avatar is None or avatar.leaving_since is not None:
                avatar = _Avatar(pid, now)
                self._avatars[pid] = avatar
                first = True
            else:
                first = False

            # Kutu merkezi -> sahnede sağ/sol; kutu yüksekliği -> derinlik
            avatar.target_x = _clamp(((x1 + x2) / 2.0) / fw, 0.08, 0.92)
            h_ratio = (y2 - y1) / float(fh)
            avatar.target_depth = _clamp((h_ratio - 0.06) / (0.40 - 0.06))
            if first:
                avatar.x, avatar.depth = avatar.target_x, avatar.target_depth
            avatar.last_seen_ms = now
            avatar.set_state(p.get('state', 'pending'), now)

        # Verisi gelmeyen kişileri yavaşça sahneden çıkar
        for pid, avatar in self._avatars.items():
            if pid not in seen and avatar.leaving_since is None \
                    and now - avatar.last_seen_ms > MISSING_GRACE_MS:
                avatar.leaving_since = now

    @pyqtSlot()
    def clear(self):
        """Kamera durdurulduğunda sahneyi boşaltır."""
        now = self._clock.elapsed()
        for avatar in self._avatars.values():
            if avatar.leaving_since is None:
                avatar.leaving_since = now

    # ------------------------------------------------------------------
    # Animasyon döngüsü
    # ------------------------------------------------------------------
    def _tick(self):
        now = self._clock.elapsed()
        for avatar in self._avatars.values():
            # Konumu yumuşak takip (kare hızından bağımsız üstel yumuşatma)
            k = 0.18
            avatar.x += (avatar.target_x - avatar.x) * k
            avatar.depth += (avatar.target_depth - avatar.depth) * k
            if avatar.leaving_since is None and now - avatar.last_seen_ms > MISSING_GRACE_MS:
                avatar.leaving_since = now
        # Tamamen kaybolanları sil
        self._avatars = {
            pid: a for pid, a in self._avatars.items()
            if not (a.leaving_since is not None and now - a.leaving_since > FADE_MS)
        }
        self.update()

    # ------------------------------------------------------------------
    # Geometri
    # ------------------------------------------------------------------
    @staticmethod
    def _build_figure_path() -> QPainterPath:
        """Ayakları (0,0) noktasında olan stilize insan silüeti (yükseklik = FIGURE_HEIGHT)."""
        H = FIGURE_HEIGHT
        path = QPainterPath()
        path.setFillRule(Qt.WindingFill)
        # Baş ve boyun
        path.addEllipse(QPointF(0, -0.865 * H), 0.072 * H, 0.078 * H)
        path.addRoundedRect(QRectF(-0.03 * H, -0.80 * H, 0.06 * H, 0.06 * H), 4, 4)
        # Gövde (omuzlardan kalçaya daralan form)
        torso = QPainterPath()
        torso.moveTo(-0.15 * H, -0.74 * H)
        torso.quadTo(0, -0.77 * H, 0.15 * H, -0.74 * H)
        torso.quadTo(0.17 * H, -0.72 * H, 0.16 * H, -0.66 * H)
        torso.lineTo(0.11 * H, -0.43 * H)
        torso.lineTo(-0.11 * H, -0.43 * H)
        torso.lineTo(-0.16 * H, -0.66 * H)
        torso.quadTo(-0.17 * H, -0.72 * H, -0.15 * H, -0.74 * H)
        path.addPath(torso)
        # Kollar
        for side in (-1, 1):
            arm = QPainterPath()
            arm.moveTo(side * 0.15 * H, -0.73 * H)
            arm.lineTo(side * 0.205 * H, -0.70 * H)
            arm.lineTo(side * 0.225 * H, -0.47 * H)
            arm.quadTo(side * 0.21 * H, -0.44 * H, side * 0.185 * H, -0.46 * H)
            arm.lineTo(side * 0.165 * H, -0.65 * H)
            arm.closeSubpath()
            path.addPath(arm)
        # Bacaklar
        path.addRoundedRect(QRectF(-0.105 * H, -0.45 * H, 0.09 * H, 0.45 * H), 6, 6)
        path.addRoundedRect(QRectF(0.015 * H, -0.45 * H, 0.09 * H, 0.45 * H), 6, 6)
        return path

    def _scene_geometry(self):
        w, h = self.width(), self.height()
        horizon = h * 0.30
        floor_top = horizon + h * 0.06
        floor_bottom = h - 26
        return w, h, horizon, floor_top, floor_bottom

    def _avatar_screen_pos(self, avatar: _Avatar):
        w, h, horizon, floor_top, floor_bottom = self._scene_geometry()
        d = _clamp(avatar.depth)
        feet_y = _lerp(floor_top + (floor_bottom - floor_top) * 0.35, floor_bottom - 8, d)
        # Perspektif: uzaktaki kişiler merkeze yakınsar
        spread = _lerp(0.55, 1.0, d)
        x = w / 2.0 + (avatar.x - 0.5) * w * 0.9 * spread
        max_scale = (feet_y - 40) / (FIGURE_HEIGHT * 1.15)
        scale = min(_lerp(0.55, 1.15, d) * (h / 620.0), max_scale)
        return x, feet_y, max(0.25, scale)

    # ------------------------------------------------------------------
    # Çizim
    # ------------------------------------------------------------------
    def paintEvent(self, _event):
        now = self._clock.elapsed()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)

        self._draw_background(p, now)
        avatars = sorted(self._avatars.values(), key=lambda a: a.depth)  # uzaktan yakına
        for avatar in avatars:
            self._draw_avatar(p, avatar, now)
        self._draw_hud(p, now)
        p.end()

    def _draw_background(self, p: QPainter, now: int):
        w, h, horizon, floor_top, floor_bottom = self._scene_geometry()

        bg = QLinearGradient(0, 0, 0, h)
        bg.setColorAt(0.0, C_BG_TOP)
        bg.setColorAt(1.0, C_BG_BOTTOM)
        p.fillRect(QRectF(self.rect()), QBrush(bg))

        # Ufuk parıltısı
        glow = QRadialGradient(QPointF(w / 2, horizon), w * 0.6)
        glow.setColorAt(0.0, _with_alpha(C_GRID, 45))
        glow.setColorAt(1.0, _with_alpha(C_GRID, 0))
        p.fillRect(QRectF(0, 0, w, h), QBrush(glow))

        # Perspektif zemin ızgarası (kaçış noktası ufuk merkezinde)
        vx, vy = w / 2.0, horizon
        pen = QPen(_with_alpha(C_GRID, 55), 1)
        p.setPen(pen)
        for i in range(-12, 13):
            bx = w / 2.0 + i * (w / 10.0)
            t = (floor_top - vy) / (h - vy)
            sx = vx + (bx - vx) * t
            p.drawLine(QPointF(sx, floor_top), QPointF(bx, h))
        # Yatay çizgiler: kameraya yaklaştıkça aralık açılır; zemin yavaşça akar
        offset = (now / 2500.0) % 1.0
        for i in range(14):
            t = ((i + offset) / 14.0) ** 2.2
            y = _lerp(floor_top, h, t)
            p.setPen(QPen(_with_alpha(C_GRID, int(25 + 60 * t)), 1))
            p.drawLine(QPointF(0, y), QPointF(w, y))

        # Ufuk çizgisi
        p.setPen(QPen(_with_alpha(C_GRID, 120), 1.5))
        p.drawLine(QPointF(0, floor_top), QPointF(w, floor_top))

        # Dikey tarama ışığı
        scan_x = (now / 3200.0 % 1.0) * (w + 160) - 80
        scan = QLinearGradient(scan_x - 80, 0, scan_x + 80, 0)
        scan.setColorAt(0.0, _with_alpha(C_GRID, 0))
        scan.setColorAt(0.5, _with_alpha(C_GRID, 28))
        scan.setColorAt(1.0, _with_alpha(C_GRID, 0))
        p.fillRect(QRectF(scan_x - 80, floor_top, 160, h - floor_top), QBrush(scan))

    def _draw_avatar(self, p: QPainter, avatar: _Avatar, now: int):
        opacity = avatar.opacity(now)
        if opacity <= 0.01:
            return
        color = STATE_COLORS.get(avatar.state, C_PENDING)
        x, feet_y, scale = self._avatar_screen_pos(avatar)
        H = FIGURE_HEIGHT
        pulse = 0.5 + 0.5 * math.sin(now / 160.0)

        p.save()
        p.translate(x, feet_y)
        p.scale(scale, scale)
        p.setOpacity(opacity)

        # Zemin halkası ve gölge
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 110))
        p.drawEllipse(QPointF(0, 0), 0.24 * H, 0.05 * H)
        ring_alpha = 200 if avatar.state != 'head' else int(120 + 135 * pulse)
        ring_r = 0.27 * H * (1.0 + (0.12 * pulse if avatar.state == 'head' else 0.0))
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(_with_alpha(color, ring_alpha), 3))
        p.drawEllipse(QPointF(0, 0), ring_r, ring_r * 0.22)
        p.setPen(QPen(_with_alpha(color, 70), 8))
        p.drawEllipse(QPointF(0, 0), ring_r, ring_r * 0.22)

        # Holografik gövde: degrade dolgu + katmanlı parıltı kenarı
        body = QLinearGradient(0, -H, 0, 0)
        body.setColorAt(0.0, _with_alpha(color, 150))
        body.setColorAt(0.6, _with_alpha(color, 70))
        body.setColorAt(1.0, _with_alpha(color, 25))
        if avatar.state == 'pending':
            body.setColorAt(0.0, _with_alpha(color, 70))
            body.setColorAt(1.0, _with_alpha(color, 10))
        for width, alpha in ((14, 25), (7, 50)):
            p.setPen(QPen(_with_alpha(color, alpha), width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.setBrush(Qt.NoBrush)
            p.drawPath(self._figure)
        edge = QPen(_with_alpha(color, 230), 2)
        if avatar.state == 'pending':
            edge.setStyle(Qt.DashLine)
        p.setPen(edge)
        p.setBrush(QBrush(body))
        p.drawPath(self._figure)

        # Hologram tarama çizgileri (gövdenin içinde)
        p.save()
        p.setClipPath(self._figure)
        p.setPen(QPen(_with_alpha(QColor(255, 255, 255), 22), 1))
        for yy in range(int(-H), 0, 6):
            p.drawLine(QPointF(-0.3 * H, yy), QPointF(0.3 * H, yy))
        if avatar.state == 'pending':
            band_y = -H + ((now / 1400.0) % 1.0) * H * 1.1
            band = QLinearGradient(0, band_y - 18, 0, band_y + 18)
            band.setColorAt(0.0, _with_alpha(C_GRID, 0))
            band.setColorAt(0.5, _with_alpha(C_GRID, 160))
            band.setColorAt(1.0, _with_alpha(C_GRID, 0))
            p.fillRect(QRectF(-0.3 * H, band_y - 18, 0.6 * H, 36), QBrush(band))
        p.restore()

        # Baret (takma / çıkarma animasyonu)
        self._draw_helmet(p, avatar, now)

        # Baretsiz uyarısı: başın üzerinde yanıp sönen ünlem rozeti
        if avatar.state == 'head' and avatar.helmet_progress(now) < 0.05:
            head_top = -0.94 * H
            p.setPen(QPen(_with_alpha(C_DANGER, int(150 + 105 * pulse)), 3, Qt.DashLine))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(QPointF(0, -0.865 * H), 0.11 * H, 0.115 * H)
            badge_c = QPointF(0, head_top - 0.11 * H)
            p.setPen(Qt.NoPen)
            p.setBrush(_with_alpha(C_DANGER, int(180 + 75 * pulse)))
            p.drawEllipse(badge_c, 0.06 * H, 0.06 * H)
            p.setPen(QPen(QColor(255, 255, 255), 3))
            font = QFont("Segoe UI", int(0.07 * H))
            font.setBold(True)
            p.setFont(font)
            p.drawText(QRectF(badge_c.x() - 0.06 * H, badge_c.y() - 0.06 * H, 0.12 * H, 0.12 * H),
                       Qt.AlignCenter, "!")

        p.restore()

        # Etiket (ölçekten bağımsız okunabilir boyutta)
        self._draw_label(p, avatar, x, feet_y, scale, color, opacity)

    def _draw_helmet(self, p: QPainter, avatar: _Avatar, now: int):
        progress = avatar.helmet_progress(now)
        if progress <= 0.001 and avatar.helmet_to == 0.0:
            return
        H = FIGURE_HEIGHT
        t = avatar.helmet_anim_t(now)
        if avatar.helmet_to == 1.0:
            # Takma: yukarıdan düşüp zıplayarak oturur
            eased = self._drop_ease.valueForProgress(t)
            start = avatar.helmet_from
            fall = (1.0 - _lerp(start, 1.0, eased)) * 0.55 * H
            alpha = _clamp(0.25 + 0.75 * min(1.0, t * 3 + start))
        else:
            # Çıkarma: hafif yukarı kalkıp solar
            eased = self._lift_ease.valueForProgress(t)
            fall = -eased * 0.35 * H
            alpha = _clamp(avatar.helmet_from * (1.0 - t))
        if alpha <= 0.01:
            return

        p.save()
        p.setOpacity(p.opacity() * alpha)
        p.translate(0, -fall)
        cy = -0.895 * H   # baretin oturduğu yükseklik

        # Kubbe
        dome = QPainterPath()
        dome.moveTo(-0.098 * H, cy + 0.012 * H)
        dome.cubicTo(-0.098 * H, cy - 0.11 * H, 0.098 * H, cy - 0.11 * H, 0.098 * H, cy + 0.012 * H)
        dome.closeSubpath()
        grad = QLinearGradient(-0.1 * H, cy - 0.1 * H, 0.1 * H, cy)
        grad.setColorAt(0.0, C_HELMET.lighter(150))
        grad.setColorAt(0.45, C_HELMET)
        grad.setColorAt(1.0, C_HELMET.darker(140))
        p.setPen(QPen(C_HELMET.darker(170), 1.5))
        p.setBrush(QBrush(grad))
        p.drawPath(dome)
        # Orta sırt çizgisi
        p.setPen(QPen(C_HELMET.darker(125), 3))
        p.drawLine(QPointF(0, cy - 0.082 * H), QPointF(0, cy + 0.008 * H))
        # Siperlik
        p.setPen(QPen(C_HELMET.darker(170), 1.5))
        p.setBrush(C_HELMET.darker(115))
        p.drawRoundedRect(QRectF(-0.125 * H, cy + 0.004 * H, 0.25 * H, 0.024 * H), 4, 4)
        # Parlama
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 90))
        p.drawEllipse(QPointF(-0.04 * H, cy - 0.05 * H), 0.025 * H, 0.012 * H)
        p.restore()

        # Oturma anında parlama halkası
        if avatar.helmet_to == 1.0 and 0.55 < t < 1.0:
            flash = 1.0 - (t - 0.55) / 0.45
            p.setPen(QPen(_with_alpha(C_HELMET, int(200 * flash)), 2))
            p.setBrush(Qt.NoBrush)
            r = 0.12 * H + (1.0 - flash) * 0.12 * H
            p.drawEllipse(QPointF(0, cy), r, r * 0.45)

    def _draw_label(self, p, avatar, x, feet_y, scale, color, opacity):
        text = f"#{avatar.id}  {STATE_LABELS.get(avatar.state, '')}"
        font = QFont("Segoe UI", 9)
        font.setBold(True)
        p.setFont(font)
        fm = p.fontMetrics()
        tw = fm.horizontalAdvance(text) + 16
        th = fm.height() + 6
        top = feet_y - FIGURE_HEIGHT * scale * 1.18 - th
        top = max(4.0, top)
        rect = QRectF(x - tw / 2, top, tw, th)
        p.save()
        p.setOpacity(opacity)
        p.setPen(QPen(_with_alpha(color, 220), 1))
        p.setBrush(QColor(15, 23, 42, 210))
        p.drawRoundedRect(rect, th / 2, th / 2)
        p.setPen(C_TEXT)
        p.drawText(rect, Qt.AlignCenter, text)
        p.restore()

    def _draw_hud(self, p: QPainter, now: int):
        w, h, horizon, floor_top, floor_bottom = self._scene_geometry()
        active = [a for a in self._avatars.values() if a.leaving_since is None]
        n_safe = sum(1 for a in active if a.state == 'helmet')
        n_danger = sum(1 for a in active if a.state == 'head')
        n_pending = sum(1 for a in active if a.state == 'pending')

        # Başlık
        title_font = QFont("Segoe UI", 11)
        title_font.setBold(True)
        p.setFont(title_font)
        p.setPen(C_TEXT)
        p.drawText(QRectF(14, 10, w - 28, 22), Qt.AlignLeft | Qt.AlignVCenter, "DİJİTAL İKİZ · SAHA GÖRÜNÜMÜ")
        live_on = (now // 600) % 2 == 0
        p.setPen(Qt.NoPen)
        p.setBrush(_with_alpha(C_DANGER, 255 if live_on else 90))
        p.drawEllipse(QPointF(w - 62, 21), 4, 4)
        small = QFont("Segoe UI", 8)
        small.setBold(True)
        p.setFont(small)
        p.setPen(C_MUTED)
        p.drawText(QRectF(w - 54, 12, 44, 18), Qt.AlignLeft | Qt.AlignVCenter, "CANLI")

        # Sayaç rozetleri
        chips = [(f"BARETLİ {n_safe}", C_SAFE), (f"BARETSİZ {n_danger}", C_DANGER), (f"TARANIYOR {n_pending}", C_PENDING)]
        cx = 14.0
        fm = p.fontMetrics()
        for text, color in chips:
            cw = fm.horizontalAdvance(text) + 18
            rect = QRectF(cx, 38, cw, 20)
            p.setPen(QPen(_with_alpha(color, 200), 1))
            p.setBrush(_with_alpha(color, 40))
            p.drawRoundedRect(rect, 10, 10)
            p.setPen(C_TEXT)
            p.drawText(rect, Qt.AlignCenter, text)
            cx += cw + 6

        # Boş sahne: radar efekti
        if not self._avatars:
            center = QPointF(w / 2.0, (floor_top + floor_bottom) / 2.0)
            for i in range(3):
                phase = ((now / 2000.0) + i / 3.0) % 1.0
                r = 20 + phase * min(w, h) * 0.35
                p.setPen(QPen(_with_alpha(C_GRID, int(140 * (1 - phase))), 2))
                p.setBrush(Qt.NoBrush)
                p.drawEllipse(center, r, r * 0.35)
            info = QFont("Segoe UI", 10)
            p.setFont(info)
            p.setPen(C_MUTED)
            p.drawText(QRectF(0, center.y() - 60, w, 20), Qt.AlignCenter, "Sahada kişi algılanmadı")
