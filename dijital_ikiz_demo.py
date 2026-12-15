# -*- coding: utf-8 -*-
"""
Dijital İkiz paneli için kamerasız demo (v2).

Çalıştırma:  python dijital_ikiz_demo.py

Kamera ve model olmadan, sahte kişi verisiyle tüm modları 22 saniyelik bir
döngüde gösterir:
   0- 4 sn : Saha boş -> BEKLEME modu, kendi etrafında dönen 3D baret
   4 sn    : #1 girer, önce taranır, sonra BARETSİZ -> ALARM (buzzer ritminde)
   7 sn    : #2 baretli olarak girer
   9 sn    : #1 baret takar (takma animasyonu) -> GÜVENLİ
  12-17 sn : #3 uzaktan girer, baretsiz -> tekrar ALARM, sonra sahadan çıkar
  18 sn    : herkes çıkar -> BEKLEME
Klavye: H -> #1'in baretini tak/çıkar,  Boşluk -> döngüyü baştan başlat
"""

import math
import sys

from PyQt5.QtCore import Qt, QTimer, QElapsedTimer
from PyQt5.QtWidgets import QApplication, QMainWindow

from digital_twin import DigitalTwinWidget

FRAME_W, FRAME_H = 640, 480
LOOP_S = 22.0


def _box(cx, h_ratio):
    """Merkez x ve kutu yükseklik oranından sahte bir kafa kutusu üretir."""
    bh = h_ratio * FRAME_H
    bw = bh * 0.8
    y1 = 60
    return (cx - bw / 2, y1, cx + bw / 2, y1 + bh)


def _person(pid, state, cx, h_ratio):
    return {'id': pid, 'state': state, 'box': _box(cx, h_ratio), 'frame_w': FRAME_W, 'frame_h': FRAME_H}


class DemoWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Dijital İkiz Demo v2")
        self.resize(640, 720)
        self.twin = DigitalTwinWidget()
        self.setCentralWidget(self.twin)
        self.clock = QElapsedTimer()
        self.clock.start()
        self.manual_override = None
        self.fake_filtered = 0
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._feed)
        self.timer.start(33)   # kamera gibi saniyede ~30 veri

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_H:
            current = self.manual_override or 'head'
            self.manual_override = 'helmet' if current == 'head' else 'head'
        elif event.key() == Qt.Key_Space:
            self.twin.clear()
            self.clock.restart()
            self.manual_override = None

    def _feed(self):
        t = (self.clock.elapsed() / 1000.0) % LOOP_S
        people = []

        if 4 < t < 18:
            state1 = 'pending' if t < 5.2 else ('head' if t < 9 else 'helmet')
            if self.manual_override and t >= 5.2:
                state1 = self.manual_override
            people.append(_person(1, state1, 220 + 25 * math.sin(t * 0.8), 0.34))
        if 7 < t < 18:
            people.append(_person(2, 'helmet', 450 + 90 * math.sin(t * 0.5), 0.2))
        if 12 < t < 17:
            state3 = 'pending' if t < 13.2 else 'head'
            people.append(_person(3, state3, 330 - 35 * (t - 12), 0.10 + 0.012 * (t - 12)))

        # Kişi doğrulama katmanının ara sıra hayalet tespit elemesini taklit et
        if int(t * 10) % 37 == 0:
            self.fake_filtered += 1
            self.twin.set_filter_stats(self.fake_filtered)

        self.twin.update_people(people)

        # Ana uygulamadaki karar: baretsiz varsa ALARM, sadece baretli varsa GÜVENLİ, yoksa BEKLEME
        heads = sum(1 for p in people if p['state'] == 'head')
        helmets = sum(1 for p in people if p['state'] == 'helmet')
        if heads:
            self.twin.set_system_state('hazard', heads)
        elif helmets:
            self.twin.set_system_state('safe', 0)
        else:
            self.twin.set_system_state('standby', 0)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    win = DemoWindow()
    win.show()
    sys.exit(app.exec_())
