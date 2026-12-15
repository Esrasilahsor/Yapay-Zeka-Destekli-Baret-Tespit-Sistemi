# -*- coding: utf-8 -*-
"""
==============================================================================
DİJİTAL İKİZ PANELİ (DigitalTwinWidget) — v2
==============================================================================
Kamerada algılanan her kişiyi, sağ panelde perspektifli bir "saha" üzerinde
holografik bir silüet olarak canlandırır ve sistemin genel durumunu
(BEKLEME / GÜVENLİ / İHLAL) göz alıcı biçimde gösterir.

Modlar:
  - BEKLEME : Sahada kimse yokken ortada kendi etrafında dönen 3D baret,
              altında dönen platform halkaları ve "SİSTEM HAZIR" yazısı.
  - GÜVENLİ : Yeşil durum bandı, baretli silüetler.
  - İHLAL   : Arduino buzzer'ı ile AYNI RİTİMDE (140 ms açık / 140 ms kapalı)
              yanıp sönen kırmızı kenar parlaması, kayan sarı-siyah ikaz
              şeritleri ve "BARETSİZ PERSONEL" uyarı bandı.

Ek olarak:
  - Olay akışı  : "#3 BARETSİZ", "#3 BARET TAKTI" gibi anlık bildirim kartları
  - AI doğrulama: Kişi doğrulama katmanının elediği hayalet tespit sayısı

Bu sınıf yalnızca çizimden sorumludur (Single Responsibility). Veriyi
`update_people()`, `set_system_state()` ve `set_filter_stats()` slotlarıyla
alır; algılama koduna bağımlılığı yoktur.
==============================================================================
"""

import math
import time
from collections import deque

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
C_PANEL = QColor(15, 23, 42, 215)

STATE_COLORS = {'helmet': C_SAFE, 'head': C_DANGER, 'pending': C_PENDING}
STATE_LABELS = {'helmet': 'BARETLİ', 'head': 'BARETSİZ', 'pending': 'TARANIYOR'}

FIGURE_HEIGHT = 200.0     # silüetin referans yüksekliği (piksel, ölçek 1.0'da)
HELMET_DROP_MS = 900      # baret takma animasyon süresi
HELMET_LIFT_MS = 500      # baret çıkarma animasyon süresi
FADE_MS = 400             # kişi belirme / kaybolma süresi
MISSING_GRACE_MS = 600    # veri gelmezse kişinin sahnede kalma süresi

# Arduino buzzer ritmi: arduino_firmware.ino -> 140 ms'de bir aç/kapa (periyot 280 ms)
BUZZER_HALF_PERIOD_MS = 140
EVENT_LIFETIME_MS = 8000  # olay kartının ekranda kalma süresi
MAX_EVENTS = 4


def _with_alpha(color: QColor, alpha: int) -> QColor:
    c = QColor(color)
    c.setAlpha(max(0, min(255, int(alpha))))
    return c


def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _clamp(v: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, v))


def _bold_font(size: int) -> QFont:
    f = QFont("Segoe UI", size)
    f.setBold(True)
    return f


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
        self.ever_confirmed = False
        # Baret animasyonu: 0 = kafada yok, 1 = kafada
        self.helmet_from = 0.0
        self.helmet_to = 0.0
        self.helmet_anim_start = now_ms
        self.helmet_anim_ms = HELMET_DROP_MS

    def set_state(self, state: str, now_ms: int):
        """Durumu günceller; değiştiyse önceki durumu döndürür, değişmediyse None."""
        if state == self.state:
            return None
        target = 1.0 if state == 'helmet' else 0.0
        if target != self.helmet_to:
            self.helmet_from = self.helmet_progress(now_ms)
            self.helmet_to = target
            self.helmet_anim_start = now_ms
            self.helmet_anim_ms = HELMET_DROP_MS if target == 1.0 else HELMET_LIFT_MS
        previous, self.state = self.state, state
        return previous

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
    """Algılanan kişileri 2.5D holografik silüetlerle gösteren, durum odaklı panel."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMinimumSize(320, 380)
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)

        self._avatars = {}
        self._clock = QElapsedTimer()
        self._clock.start()
        self._drop_ease = QEasingCurve(QEasingCurve.OutBounce)
        self._lift_ease = QEasingCurve(QEasingCurve.InBack)
        self._figure = self._build_figure_path()

        # Sistem durumu (ana pencere / Arduino ile aynı karar)
        self._system_state = 'standby'
        self._hazard_count = 0
        self._state_since = 0
        self._events = deque(maxlen=MAX_EVENTS)
        self._filtered_total = 0

        # Veri saniyede ~30 kez gelse de animasyon kendi saatine göre akar (~60 FPS)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(16)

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
            first = avatar is None or avatar.leaving_since is not None
            if first:
                avatar = _Avatar(pid, now)
                self._avatars[pid] = avatar

            # Kutu merkezi -> sahnede sağ/sol; kutu yüksekliği -> derinlik
            avatar.target_x = _clamp(((x1 + x2) / 2.0) / fw, 0.08, 0.92)
            h_ratio = (y2 - y1) / float(fh)
            avatar.target_depth = _clamp((h_ratio - 0.06) / (0.40 - 0.06))
            if first:
                avatar.x, avatar.depth = avatar.target_x, avatar.target_depth
            avatar.last_seen_ms = now

            new_state = p.get('state', 'pending')
            previous = avatar.set_state(new_state, now)
            if previous is not None:
                self._on_avatar_state_change(avatar, previous, new_state, now)

        for pid, avatar in self._avatars.items():
            if pid not in seen and avatar.leaving_since is None \
                    and now - avatar.last_seen_ms > MISSING_GRACE_MS:
                self._start_leaving(avatar, now)

    @pyqtSlot()
    def clear(self):
        """Kamera durdurulduğunda sahneyi boşaltır ve bekleme moduna döner."""
        now = self._clock.elapsed()
        for avatar in self._avatars.values():
            if avatar.leaving_since is None:
                avatar.leaving_since = now
        self.set_system_state('standby', 0)

    @pyqtSlot(str, int)
    def set_system_state(self, state: str, hazard_count: int = 0):
        """
        Ana pencerenin Arduino'ya gönderdiği kararla AYNI durum.
        state: 'standby' | 'safe' | 'hazard'
        """
        if state not in ('standby', 'safe', 'hazard'):
            return
        now = self._clock.elapsed()
        if state != self._system_state:
            self._state_since = now   # buzzer ritmiyle faz eşitleme: alarm 'açık' fazda başlar
            if state == 'hazard':
                self._push_event("ALARM DEVREDE · BUZZER AKTİF", C_DANGER, now)
            elif state == 'safe' and self._system_state == 'hazard':
                self._push_event("ALARM SUSTU · SAHA GÜVENLİ", C_SAFE, now)
        self._system_state = state
        self._hazard_count = hazard_count

    @pyqtSlot(int)
    def set_filter_stats(self, filtered_total: int):
        """Kişi doğrulama katmanının elediği toplam hayalet tespit sayısı."""
        self._filtered_total = max(0, int(filtered_total))

    # ------------------------------------------------------------------
    # Olaylar
    # ------------------------------------------------------------------
    def _push_event(self, text: str, color: QColor, now: int):
        self._events.appendleft({'text': text, 'color': color, 'at': now,
                                 'clock': time.strftime("%H:%M:%S")})

    def _on_avatar_state_change(self, avatar, previous, new_state, now):
        if new_state == 'head':
            self._push_event(f"#{avatar.id} BARETSİZ TESPİT EDİLDİ", C_DANGER, now)
        elif new_state == 'helmet':
            if previous == 'head':
                self._push_event(f"#{avatar.id} BARET TAKTI ✓", C_SAFE, now)
            elif not avatar.ever_confirmed:
                self._push_event(f"#{avatar.id} BARETLİ OLARAK DOĞRULANDI", C_SAFE, now)
        if new_state in ('head', 'helmet'):
            avatar.ever_confirmed = True

    def _start_leaving(self, avatar, now):
        avatar.leaving_since = now
        if avatar.ever_confirmed:
            self._push_event(f"#{avatar.id} SAHADAN AYRILDI", C_MUTED, now)

    # ------------------------------------------------------------------
    # Animasyon döngüsü
    # ------------------------------------------------------------------
    def _tick(self):
        now = self._clock.elapsed()
        for avatar in self._avatars.values():
            k = 0.12   # konumu yumuşak takip (titremesiz hareket)
            avatar.x += (avatar.target_x - avatar.x) * k
            avatar.depth += (avatar.target_depth - avatar.depth) * k
            if avatar.leaving_since is None and now - avatar.last_seen_ms > MISSING_GRACE_MS:
                self._start_leaving(avatar, now)
        self._avatars = {
            pid: a for pid, a in self._avatars.items()
            if not (a.leaving_since is not None and now - a.leaving_since > FADE_MS)
        }
        while self._events and now - self._events[-1]['at'] > EVENT_LIFETIME_MS:
            self._events.pop()
        self.update()

    def _alarm_on(self, now: int) -> bool:
        """Buzzer ile aynı fazda mı? (140 ms açık / 140 ms kapalı)"""
        if self._system_state != 'hazard':
            return False
        return ((now - self._state_since) // BUZZER_HALF_PERIOD_MS) % 2 == 0

    # ------------------------------------------------------------------
    # Geometri
    # ------------------------------------------------------------------
    @staticmethod
    def _build_figure_path() -> QPainterPath:
        """Ayakları (0,0) noktasında olan stilize insan silüeti (yükseklik = FIGURE_HEIGHT)."""
        H = FIGURE_HEIGHT
        path = QPainterPath()
        path.setFillRule(Qt.WindingFill)
        path.addEllipse(QPointF(0, -0.865 * H), 0.072 * H, 0.078 * H)                # baş
        path.addRoundedRect(QRectF(-0.032 * H, -0.80 * H, 0.064 * H, 0.08 * H), 4, 4)  # boyun
        torso = QPainterPath()
        torso.moveTo(-0.15 * H, -0.74 * H)
        torso.quadTo(0, -0.775 * H, 0.15 * H, -0.74 * H)
        torso.quadTo(0.175 * H, -0.72 * H, 0.165 * H, -0.66 * H)
        torso.lineTo(0.115 * H, -0.42 * H)
        torso.lineTo(-0.115 * H, -0.42 * H)
        torso.lineTo(-0.165 * H, -0.66 * H)
        torso.quadTo(-0.175 * H, -0.72 * H, -0.15 * H, -0.74 * H)
        path.addPath(torso)
        for side in (-1, 1):
            arm = QPainterPath()
            arm.moveTo(side * 0.14 * H, -0.74 * H)
            arm.lineTo(side * 0.205 * H, -0.705 * H)
            arm.lineTo(side * 0.228 * H, -0.47 * H)
            arm.quadTo(side * 0.215 * H, -0.435 * H, side * 0.185 * H, -0.455 * H)
            arm.lineTo(side * 0.158 * H, -0.65 * H)
            arm.closeSubpath()
            path.addPath(arm)
        path.addRoundedRect(QRectF(-0.108 * H, -0.47 * H, 0.098 * H, 0.47 * H), 7, 7)  # sol bacak
        path.addRoundedRect(QRectF(0.010 * H, -0.47 * H, 0.098 * H, 0.47 * H), 7, 7)   # sağ bacak
        # Parçaları tek gövdede birleştir: iç kenar çizgileri kaybolur, akıcı silüet oluşur
        return path.simplified()

    def _scene_geometry(self):
        w, h = self.width(), self.height()
        horizon = h * 0.22
        floor_top = horizon + h * 0.05
        floor_bottom = h - 22
        return w, h, horizon, floor_top, floor_bottom

    def _avatar_screen_pos(self, avatar: _Avatar):
        w, h, horizon, floor_top, floor_bottom = self._scene_geometry()
        d = _clamp(avatar.depth)
        feet_y = _lerp(floor_top + (floor_bottom - floor_top) * 0.42, floor_bottom - 10, d)
        spread = _lerp(0.55, 1.0, d)
        x = w / 2.0 + (avatar.x - 0.5) * w * 0.88 * spread
        max_scale = (feet_y - 120) / (FIGURE_HEIGHT * 1.12)
        scale = min(_lerp(0.62, 1.25, d) * (h / 600.0), max_scale)
        return x, feet_y, max(0.25, scale)

    # ------------------------------------------------------------------
    # Çizim
    # ------------------------------------------------------------------
    def paintEvent(self, _event):
        now = self._clock.elapsed()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)

        self._draw_background(p, now)
        active = [a for a in self._avatars.values() if a.leaving_since is None]
        if not active and self._system_state != 'hazard':
            self._draw_standby_helmet(p, now)
        for avatar in sorted(self._avatars.values(), key=lambda a: a.depth):  # uzaktan yakına
            self._draw_avatar(p, avatar, now)
        if self._system_state == 'hazard':
            self._draw_hazard_overlay(p, now)
        self._draw_hud(p, now, active)
        self._draw_status_banner(p, now)
        self._draw_events(p, now)
        self._draw_filter_stats(p)
        p.end()

    def _draw_background(self, p: QPainter, now: int):
        w, h, horizon, floor_top, floor_bottom = self._scene_geometry()
        hazard = self._system_state == 'hazard'
        grid = C_DANGER if hazard else C_GRID

        bg = QLinearGradient(0, 0, 0, h)
        bg.setColorAt(0.0, C_BG_TOP)
        bg.setColorAt(1.0, QColor(30, 10, 16) if hazard else C_BG_BOTTOM)
        p.fillRect(QRectF(self.rect()), QBrush(bg))

        glow = QRadialGradient(QPointF(w / 2, horizon), w * 0.6)
        glow.setColorAt(0.0, _with_alpha(grid, 50))
        glow.setColorAt(1.0, _with_alpha(grid, 0))
        p.fillRect(QRectF(0, 0, w, h), QBrush(glow))

        vx, vy = w / 2.0, horizon
        p.setPen(QPen(_with_alpha(grid, 55), 1))
        t_top = (floor_top - vy) / max(1.0, (h - vy))
        for i in range(-12, 13):
            bx = w / 2.0 + i * (w / 10.0)
            sx = vx + (bx - vx) * t_top
            p.drawLine(QPointF(sx, floor_top), QPointF(bx, h))
        offset = (now / (900.0 if hazard else 2500.0)) % 1.0   # ihlalde zemin hızlı akar
        for i in range(14):
            t = ((i + offset) / 14.0) ** 2.2
            y = _lerp(floor_top, h, t)
            p.setPen(QPen(_with_alpha(grid, int(25 + 60 * t)), 1))
            p.drawLine(QPointF(0, y), QPointF(w, y))

        p.setPen(QPen(_with_alpha(grid, 130), 1.5))
        p.drawLine(QPointF(0, floor_top), QPointF(w, floor_top))

        scan_x = (now / 3200.0 % 1.0) * (w + 160) - 80
        scan = QLinearGradient(scan_x - 80, 0, scan_x + 80, 0)
        scan.setColorAt(0.0, _with_alpha(grid, 0))
        scan.setColorAt(0.5, _with_alpha(grid, 30))
        scan.setColorAt(1.0, _with_alpha(grid, 0))
        p.fillRect(QRectF(scan_x - 80, floor_top, 160, h - floor_top), QBrush(scan))

    # ---------------------- Bekleme modu: dönen 3D baret ----------------------
    def _draw_standby_helmet(self, p: QPainter, now: int):
        w, h, horizon, floor_top, floor_bottom = self._scene_geometry()
        R = min(w, h) * 0.15
        cx = w / 2.0
        base_y = (floor_top + floor_bottom) / 2.0 + R * 0.15 + math.sin(now / 650.0) * R * 0.06
        theta = (now / 1000.0) * 1.15                 # dönüş açısı (rad)
        dome_h = R * 0.92
        brim_rx, brim_ry = R * 1.24, R * 0.27

        # Platform: zemin halkaları ve dönen kesikli halka
        plat_y = base_y + R * 0.6
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 120))
        p.drawEllipse(QPointF(cx, plat_y), R * 1.05, R * 0.2)
        for i, (rr, a) in enumerate(((1.35, 140), (1.65, 80), (1.95, 45))):
            p.setPen(QPen(_with_alpha(C_GRID, a), 2 if i == 0 else 1))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(QPointF(cx, plat_y), R * rr, R * rr * 0.2)
        dash = QPen(_with_alpha(C_HELMET, 170), 2.5)
        dash.setDashPattern([6, 10])
        dash.setDashOffset(-now / 40.0)
        p.setPen(dash)
        p.drawEllipse(QPointF(cx, plat_y), R * 1.5, R * 0.3)
        # Platformdan yükselen ışık huzmesi (yukarı doğru daralır ve söner)
        top_y = base_y - dome_h * 1.5
        beam_path = QPainterPath()
        beam_path.moveTo(cx - R * 1.35, plat_y)
        beam_path.lineTo(cx - R * 0.75, top_y)
        beam_path.lineTo(cx + R * 0.75, top_y)
        beam_path.lineTo(cx + R * 1.35, plat_y)
        beam_path.arcTo(QRectF(cx - R * 1.35, plat_y - R * 0.27, R * 2.7, R * 0.54), 0, -180)
        beam = QLinearGradient(0, plat_y, 0, top_y)
        beam.setColorAt(0.0, _with_alpha(C_GRID, 70))
        beam.setColorAt(0.5, _with_alpha(C_GRID, 22))
        beam.setColorAt(1.0, _with_alpha(C_GRID, 0))
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(beam))
        p.drawPath(beam_path)

        p.save()
        p.translate(cx, base_y)
        front = math.cos(theta)
        visor_c = QPointF(R * 1.0 * math.sin(theta), brim_ry * 0.9 * front)
        visor_rx = R * (0.28 + 0.22 * abs(front))
        visor_ry = R * 0.13

        def draw_visor():
            vg = QLinearGradient(visor_c.x(), visor_c.y() - visor_ry, visor_c.x(), visor_c.y() + visor_ry)
            vg.setColorAt(0.0, C_HELMET.darker(105))
            vg.setColorAt(1.0, C_HELMET.darker(160))
            p.setPen(QPen(C_HELMET.darker(190), 1.2))
            p.setBrush(QBrush(vg))
            p.drawEllipse(visor_c, visor_rx, visor_ry)

        # Arka siperlik ve siperlik halkası (kubbenin arkasında kalan kısım)
        if front < 0:
            draw_visor()
        p.setPen(QPen(C_HELMET.darker(190), 1.2))
        p.setBrush(C_HELMET.darker(140))
        p.drawEllipse(QPointF(0, 0), brim_rx, brim_ry)

        # Kubbe
        dome = QPainterPath()
        dome.moveTo(-R, 0)
        dome.cubicTo(-R, -dome_h * 1.33, R, -dome_h * 1.33, R, 0)
        dome.arcTo(QRectF(-R, -R * 0.2, 2 * R, R * 0.4), 0, -180)
        light_x = -R * 0.35
        dg = QRadialGradient(QPointF(light_x, -dome_h * 0.7), R * 1.5)
        dg.setColorAt(0.0, C_HELMET.lighter(160))
        dg.setColorAt(0.35, C_HELMET)
        dg.setColorAt(1.0, C_HELMET.darker(165))
        p.setPen(QPen(C_HELMET.darker(190), 1.5))
        p.setBrush(QBrush(dg))
        p.drawPath(dome)

        # Meridyen kaburgaları: dönüş hissini veren çizgiler (öndekiler görünür)
        p.save()
        p.setClipPath(dome)
        for k in range(6):
            phi = theta + k * math.pi / 3.0
            c = math.cos(phi)
            if c <= 0:
                continue
            xo = R * math.sin(phi)
            rib = QPainterPath()
            rib.moveTo(xo, R * 0.2 * c)
            rib.quadTo(xo * 1.02, -dome_h * 0.95, 0, -dome_h * 1.0)
            width = 5.0 if k == 0 else 1.6
            p.setPen(QPen(_with_alpha(C_HELMET.darker(150), int(70 + 150 * c)), width, Qt.SolidLine, Qt.RoundCap))
            p.setBrush(Qt.NoBrush)
            p.drawPath(rib)
        # İSG rozeti (dönüşle birlikte yüzeyde kayar)
        phi = theta + math.pi / 2.0
        c = math.cos(phi)
        if c > 0.15:
            bx = R * 0.72 * math.sin(phi)
            bw = R * 0.42 * c
            badge = QRectF(bx - bw / 2, -dome_h * 0.52, bw, R * 0.26)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(15, 23, 42, int(200 * c)))
            p.drawRoundedRect(badge, 4, 4)
            if c > 0.45:
                p.setPen(_with_alpha(C_HELMET, int(255 * c)))
                p.setFont(_bold_font(max(6, int(R * 0.13))))
                p.drawText(badge, Qt.AlignCenter, "İSG")
        # Parlama izi
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 80))
        p.drawEllipse(QPointF(-R * 0.42, -dome_h * 0.72), R * 0.16, R * 0.07)
        p.restore()

        # Siperlik halkasının ön yarısı ve ön siperlik
        p.setPen(QPen(C_HELMET.darker(120), 3))
        p.setBrush(Qt.NoBrush)
        p.drawArc(QRectF(-brim_rx, -brim_ry, 2 * brim_rx, 2 * brim_ry), 180 * 16, 180 * 16)
        if front >= 0:
            draw_visor()
        p.restore()

        # Hale ve yazılar
        halo = QRadialGradient(QPointF(cx, base_y - dome_h * 0.5), R * 2.2)
        halo.setColorAt(0.0, _with_alpha(C_HELMET, 40))
        halo.setColorAt(1.0, _with_alpha(C_HELMET, 0))
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(halo))
        p.drawEllipse(QPointF(cx, base_y - dome_h * 0.5), R * 2.2, R * 2.2)

        breathe = 0.6 + 0.4 * math.sin(now / 500.0)
        p.setFont(_bold_font(13))
        p.setPen(_with_alpha(C_TEXT, int(200 + 55 * breathe)))
        p.drawText(QRectF(0, plat_y + R * 0.4, w, 24), Qt.AlignCenter, "SİSTEM HAZIR")
        p.setFont(QFont("Segoe UI", 9))
        p.setPen(C_MUTED)
        dots = "." * (1 + (now // 400) % 3)
        p.drawText(QRectF(0, plat_y + R * 0.4 + 24, w, 18), Qt.AlignCenter, f"Saha izleniyor · personel bekleniyor{dots}")

    # ---------------------- Kişi silüetleri ----------------------
    def _draw_avatar(self, p: QPainter, avatar: _Avatar, now: int):
        opacity = avatar.opacity(now)
        if opacity <= 0.01:
            return
        color = STATE_COLORS.get(avatar.state, C_PENDING)
        x, feet_y, scale = self._avatar_screen_pos(avatar)
        H = FIGURE_HEIGHT
        alarm = self._alarm_on(now) and avatar.state == 'head'
        pulse = 1.0 if alarm else (0.5 + 0.5 * math.sin(now / 160.0)) * (avatar.state == 'head')

        p.save()
        p.translate(x, feet_y)
        p.scale(scale, scale)
        p.setOpacity(opacity)

        # Zemin gölgesi ve durum halkası
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 120))
        p.drawEllipse(QPointF(0, 0), 0.24 * H, 0.05 * H)
        ring_r = 0.27 * H * (1.0 + 0.18 * pulse)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(_with_alpha(color, 120 + int(135 * pulse) if avatar.state == 'head' else 200), 3))
        p.drawEllipse(QPointF(0, 0), ring_r, ring_r * 0.22)
        p.setPen(QPen(_with_alpha(color, 60 + int(80 * pulse)), 9))
        p.drawEllipse(QPointF(0, 0), ring_r, ring_r * 0.22)
        if avatar.state == 'head':
            # Buzzer ile birlikte dışa yayılan şok dalgası
            wave_t = ((now - self._state_since) % (2 * BUZZER_HALF_PERIOD_MS)) / float(2 * BUZZER_HALF_PERIOD_MS)
            wr = 0.27 * H * (1.0 + 0.9 * wave_t)
            p.setPen(QPen(_with_alpha(C_DANGER, int(170 * (1 - wave_t))), 2))
            p.drawEllipse(QPointF(0, 0), wr, wr * 0.22)

        # Holografik gövde: degrade dolgu + katmanlı parıltı kenarı
        body = QLinearGradient(0, -H, 0, 0)
        top_alpha = 150 if avatar.state != 'pending' else 70
        if alarm:
            top_alpha = 220
        body.setColorAt(0.0, _with_alpha(color, top_alpha))
        body.setColorAt(0.6, _with_alpha(color, top_alpha // 2))
        body.setColorAt(1.0, _with_alpha(color, 20))
        for width, alpha in ((16, 22 + int(40 * pulse)), (8, 45 + int(60 * pulse))):
            p.setPen(QPen(_with_alpha(color, alpha), width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.setBrush(Qt.NoBrush)
            p.drawPath(self._figure)
        edge = QPen(_with_alpha(color, 235), 2)
        if avatar.state == 'pending':
            edge.setStyle(Qt.DashLine)
        p.setPen(edge)
        p.setBrush(QBrush(body))
        p.drawPath(self._figure)

        # Hologram tarama çizgileri
        p.save()
        p.setClipPath(self._figure)
        p.setPen(QPen(_with_alpha(QColor(255, 255, 255), 20), 1))
        for yy in range(int(-H), 0, 6):
            p.drawLine(QPointF(-0.3 * H, yy), QPointF(0.3 * H, yy))
        if avatar.state == 'pending':
            band_y = -H + ((now / 1400.0) % 1.0) * H * 1.1
            band = QLinearGradient(0, band_y - 18, 0, band_y + 18)
            band.setColorAt(0.0, _with_alpha(C_GRID, 0))
            band.setColorAt(0.5, _with_alpha(C_GRID, 170))
            band.setColorAt(1.0, _with_alpha(C_GRID, 0))
            p.fillRect(QRectF(-0.3 * H, band_y - 18, 0.6 * H, 36), QBrush(band))
        p.restore()

        self._draw_helmet(p, avatar, now)

        # Baretsiz: başta yanıp sönen hedef halkası ve ünlem rozeti (buzzer ritminde)
        if avatar.state == 'head' and avatar.helmet_progress(now) < 0.05:
            p.setPen(QPen(_with_alpha(C_DANGER, 255 if alarm else 120), 3, Qt.DashLine))
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(QPointF(0, -0.865 * H), 0.115 * H, 0.12 * H)
            badge_c = QPointF(0, -1.06 * H)
            p.setPen(Qt.NoPen)
            p.setBrush(_with_alpha(C_DANGER, 255 if alarm else 150))
            p.drawEllipse(badge_c, 0.062 * H, 0.062 * H)
            p.setPen(QPen(QColor(255, 255, 255), 3))
            p.setFont(_bold_font(int(0.07 * H)))
            p.drawText(QRectF(badge_c.x() - 0.062 * H, badge_c.y() - 0.062 * H, 0.124 * H, 0.124 * H),
                       Qt.AlignCenter, "!")
        p.restore()

        self._draw_label(p, avatar, x, feet_y, scale, color, opacity)

    def _draw_helmet(self, p: QPainter, avatar: _Avatar, now: int):
        progress = avatar.helmet_progress(now)
        if progress <= 0.001 and avatar.helmet_to == 0.0:
            return
        H = FIGURE_HEIGHT
        t = avatar.helmet_anim_t(now)
        if avatar.helmet_to == 1.0:
            eased = self._drop_ease.valueForProgress(t)
            start = avatar.helmet_from
            fall = (1.0 - _lerp(start, 1.0, eased)) * 0.55 * H
            alpha = _clamp(0.25 + 0.75 * min(1.0, t * 3 + start))
        else:
            eased = self._lift_ease.valueForProgress(t)
            fall = -eased * 0.35 * H
            alpha = _clamp(avatar.helmet_from * (1.0 - t))
        if alpha <= 0.01:
            return

        p.save()
        p.setOpacity(p.opacity() * alpha)
        p.translate(0, -fall)
        cy = -0.895 * H
        dome = QPainterPath()
        dome.moveTo(-0.1 * H, cy + 0.012 * H)
        dome.cubicTo(-0.1 * H, cy - 0.112 * H, 0.1 * H, cy - 0.112 * H, 0.1 * H, cy + 0.012 * H)
        dome.closeSubpath()
        grad = QLinearGradient(-0.1 * H, cy - 0.1 * H, 0.1 * H, cy)
        grad.setColorAt(0.0, C_HELMET.lighter(150))
        grad.setColorAt(0.45, C_HELMET)
        grad.setColorAt(1.0, C_HELMET.darker(140))
        p.setPen(QPen(C_HELMET.darker(170), 1.5))
        p.setBrush(QBrush(grad))
        p.drawPath(dome)
        p.setPen(QPen(C_HELMET.darker(125), 3))
        p.drawLine(QPointF(0, cy - 0.084 * H), QPointF(0, cy + 0.008 * H))
        p.setPen(QPen(C_HELMET.darker(170), 1.5))
        p.setBrush(C_HELMET.darker(115))
        p.drawRoundedRect(QRectF(-0.128 * H, cy + 0.004 * H, 0.256 * H, 0.024 * H), 4, 4)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 90))
        p.drawEllipse(QPointF(-0.04 * H, cy - 0.05 * H), 0.025 * H, 0.012 * H)
        p.restore()

        if avatar.helmet_to == 1.0 and 0.55 < t < 1.0:
            flash = 1.0 - (t - 0.55) / 0.45
            p.setPen(QPen(_with_alpha(C_HELMET, int(220 * flash)), 2.5))
            p.setBrush(Qt.NoBrush)
            r = 0.12 * H + (1.0 - flash) * 0.16 * H
            p.drawEllipse(QPointF(0, cy), r, r * 0.45)

    def _draw_label(self, p, avatar, x, feet_y, scale, color, opacity):
        text = f"#{avatar.id}  {STATE_LABELS.get(avatar.state, '')}"
        p.setFont(_bold_font(9))
        fm = p.fontMetrics()
        tw = fm.horizontalAdvance(text) + 18
        th = fm.height() + 6
        head_top = feet_y - FIGURE_HEIGHT * scale * (1.14 if avatar.state == 'head' else 1.0)
        rect = QRectF(x - tw / 2, max(4.0, head_top - th - 4), tw, th)
        p.save()
        p.setOpacity(opacity)
        p.setPen(QPen(_with_alpha(color, 230), 1.2))
        p.setBrush(C_PANEL)
        p.drawRoundedRect(rect, th / 2, th / 2)
        p.setPen(C_TEXT)
        p.drawText(rect, Qt.AlignCenter, text)
        # Etiketten silüete ince bağlantı çizgisi
        p.setPen(QPen(_with_alpha(color, 120), 1))
        p.drawLine(QPointF(x, rect.bottom()), QPointF(x, rect.bottom() + 4))
        p.restore()

    # ---------------------- İhlal katmanı (buzzer senkron) ----------------------
    def _draw_hazard_overlay(self, p: QPainter, now: int):
        w, h = float(self.width()), float(self.height())
        on = self._alarm_on(now)
        strength = 1.0 if on else 0.35

        # Kenarlardan içeri doğru kırmızı parlama (vignette)
        edge = max(40.0, min(w, h) * 0.16)
        for rect, x1, y1, x2, y2 in (
            (QRectF(0, 0, w, edge), 0, 0, 0, edge),
            (QRectF(0, h - edge, w, edge), 0, h, 0, h - edge),
            (QRectF(0, 0, edge, h), 0, 0, edge, 0),
            (QRectF(w - edge, 0, edge, h), w, 0, w - edge, 0),
        ):
            g = QLinearGradient(x1, y1, x2, y2)
            g.setColorAt(0.0, _with_alpha(C_DANGER, int(170 * strength)))
            g.setColorAt(1.0, _with_alpha(C_DANGER, 0))
            p.fillRect(rect, QBrush(g))

        # Kayan sarı-siyah ikaz şeritleri (üst ve alt)
        stripe_h = 12.0
        shift = (now / 12.0) % 28.0
        for y0 in (0.0, h - stripe_h):
            p.save()
            p.setClipRect(QRectF(0, y0, w, stripe_h))
            p.fillRect(QRectF(0, y0, w, stripe_h), QColor(20, 20, 20, 230))
            p.setPen(Qt.NoPen)
            p.setBrush(_with_alpha(C_HELMET, 255 if on else 170))
            x = -28.0 + shift
            while x < w + 28:
                stripe = QPainterPath()
                stripe.moveTo(x, y0 + stripe_h)
                stripe.lineTo(x + 14, y0 + stripe_h)
                stripe.lineTo(x + 26, y0)
                stripe.lineTo(x + 12, y0)
                stripe.closeSubpath()
                p.drawPath(stripe)
                x += 28.0
            p.restore()

        # Köşe hedef çerçeveleri
        p.setPen(QPen(_with_alpha(C_DANGER, 255 if on else 140), 3))
        L = 26.0
        m = stripe_h + 6
        for cx, cy, dx, dy in ((m, m, 1, 1), (w - m, m, -1, 1), (m, h - m, 1, -1), (w - m, h - m, -1, -1)):
            p.drawLine(QPointF(cx, cy), QPointF(cx + dx * L, cy))
            p.drawLine(QPointF(cx, cy), QPointF(cx, cy + dy * L))

    # ---------------------- HUD, durum bandı, olaylar ----------------------
    def _draw_hud(self, p: QPainter, now: int, active):
        w = self.width()
        top = 18 if self._system_state == 'hazard' else 10
        p.setFont(_bold_font(11))
        p.setPen(C_TEXT)
        p.drawText(QRectF(14, top, w - 28, 22), Qt.AlignLeft | Qt.AlignVCenter, "DİJİTAL İKİZ · SAHA GÖRÜNÜMÜ")
        live_on = (now // 600) % 2 == 0
        p.setPen(Qt.NoPen)
        p.setBrush(_with_alpha(C_DANGER, 255 if live_on else 90))
        p.drawEllipse(QPointF(w - 62, top + 11), 4, 4)
        p.setFont(_bold_font(8))
        p.setPen(C_MUTED)
        p.drawText(QRectF(w - 54, top + 2, 44, 18), Qt.AlignLeft | Qt.AlignVCenter, "CANLI")

        n_safe = sum(1 for a in active if a.state == 'helmet')
        n_danger = sum(1 for a in active if a.state == 'head')
        n_pending = sum(1 for a in active if a.state == 'pending')
        chips = [(f"BARETLİ {n_safe}", C_SAFE), (f"BARETSİZ {n_danger}", C_DANGER),
                 (f"TARANIYOR {n_pending}", C_PENDING)]
        cx = 14.0
        fm = p.fontMetrics()
        for text, color in chips:
            cw = fm.horizontalAdvance(text) + 18
            rect = QRectF(cx, top + 28, cw, 20)
            p.setPen(QPen(_with_alpha(color, 200), 1))
            p.setBrush(_with_alpha(color, 40))
            p.drawRoundedRect(rect, 10, 10)
            p.setPen(C_TEXT)
            p.drawText(rect, Qt.AlignCenter, text)
            cx += cw + 6

    def _draw_status_banner(self, p: QPainter, now: int):
        w = float(self.width())
        top = 18 if self._system_state == 'hazard' else 10
        y = top + 56
        if self._system_state == 'hazard':
            on = self._alarm_on(now)
            text = f"⚠  BARETSİZ PERSONEL TESPİT EDİLDİ  ·  {max(1, self._hazard_count)} KİŞİ  ⚠"
            fill = _with_alpha(C_DANGER, 235 if on else 120)
            border = QColor(255, 255, 255) if on else _with_alpha(C_DANGER, 255)
            font = _bold_font(12)
            height = 40.0
        elif self._system_state == 'safe':
            text = "✓  TÜM PERSONEL BARETLİ  ·  SAHA GÜVENLİ"
            fill = _with_alpha(C_SAFE, 60)
            border = _with_alpha(C_SAFE, 220)
            font = _bold_font(10)
            height = 30.0
        else:
            return
        p.setFont(font)
        tw = p.fontMetrics().horizontalAdvance(text) + 40
        rect = QRectF((w - tw) / 2.0, y, tw, height)
        if self._system_state == 'hazard':
            # Buzzer ritminde hafif "nabız" büyümesi
            grow = 4.0 if self._alarm_on(now) else 0.0
            rect = rect.adjusted(-grow, -grow / 2, grow, grow / 2)
            glow = QRadialGradient(rect.center(), rect.width() * 0.7)
            glow.setColorAt(0.0, _with_alpha(C_DANGER, 90 if self._alarm_on(now) else 30))
            glow.setColorAt(1.0, _with_alpha(C_DANGER, 0))
            p.setPen(Qt.NoPen)
            p.setBrush(QBrush(glow))
            p.drawEllipse(rect.center(), rect.width() * 0.7, rect.height() * 1.6)
        p.setPen(QPen(border, 2))
        p.setBrush(fill)
        p.drawRoundedRect(rect, height / 2, height / 2)
        p.setPen(QColor(255, 255, 255))
        p.drawText(rect, Qt.AlignCenter, text)

    def _draw_events(self, p: QPainter, now: int):
        if not self._events:
            return
        h = float(self.height())
        bottom_pad = 24.0 if self._system_state == 'hazard' else 12.0
        p.setFont(_bold_font(8))
        fm = p.fontMetrics()
        card_h = 24.0
        y = h - bottom_pad - card_h
        for ev in list(self._events):
            age = now - ev['at']
            slide = _clamp(age / 250.0)                         # soldan kayarak girer
            fade = 1.0 - _clamp((age - (EVENT_LIFETIME_MS - 800)) / 800.0)
            text = f"{ev['clock']}   {ev['text']}"
            cw = fm.horizontalAdvance(text) + 26
            x = 12.0 - (1.0 - slide) * (cw + 20)
            rect = QRectF(x, y, cw, card_h)
            p.save()
            p.setOpacity(fade)
            p.setPen(Qt.NoPen)
            p.setBrush(C_PANEL)
            p.drawRoundedRect(rect, 6, 6)
            p.setBrush(ev['color'])
            p.drawRoundedRect(QRectF(rect.left(), rect.top(), 4, card_h), 2, 2)
            p.setPen(C_TEXT)
            p.drawText(rect.adjusted(12, 0, 0, 0), Qt.AlignLeft | Qt.AlignVCenter, text)
            p.restore()
            y -= card_h + 6

    def _draw_filter_stats(self, p: QPainter):
        if self._filtered_total <= 0:
            return
        w, h = float(self.width()), float(self.height())
        bottom_pad = 24.0 if self._system_state == 'hazard' else 12.0
        text = f"🛡 AI doğrulama: {self._filtered_total} hayalet tespit elendi"
        p.setFont(QFont("Segoe UI", 8))
        tw = p.fontMetrics().horizontalAdvance(text) + 16
        rect = QRectF(w - tw - 12, h - bottom_pad - 22, tw, 22)
        p.setPen(QPen(_with_alpha(C_GRID, 120), 1))
        p.setBrush(C_PANEL)
        p.drawRoundedRect(rect, 11, 11)
        p.setPen(C_MUTED)
        p.drawText(rect, Qt.AlignCenter, text)
