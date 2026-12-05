# -*- coding: utf-8 -*-
"""
Dijital İkiz paneli için kamerasız demo.

Çalıştırma:  python dijital_ikiz_demo.py

Kamera ve model olmadan, sahte kişi verisiyle animasyonu gösterir:
  - #1 baretsiz girer, birkaç saniye sonra baret takar (takma animasyonu)
  - #2 baretli olarak sahnede yürür
  - #3 uzaktan girer, önce "taranıyor" (bekleme) olur, sonra baretsiz olur
  - Döngü 16 saniyede bir baştan başlar
Klavye: H -> #1'in baretini tak/çıkar,  Boşluk -> sahneyi temizle
"""

import math
import sys

from PyQt5.QtCore import Qt, QTimer, QElapsedTimer
from PyQt5.QtWidgets import QApplication, QMainWindow

from digital_twin import DigitalTwinWidget

FRAME_W, FRAME_H = 640, 480


def _box(cx, h_ratio):
    """Merkez x ve kutu yükseklik oranından sahte bir kafa kutusu üretir."""
    bh = h_ratio * FRAME_H
    bw = bh * 0.8
    y1 = 60
    return (cx - bw / 2, y1, cx + bw / 2, y1 + bh)


class DemoWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Dijital İkiz Demo")
        self.resize(620, 680)
        self.twin = DigitalTwinWidget()
        self.setCentralWidget(self.twin)
        self.clock = QElapsedTimer()
        self.clock.start()
        self.manual_override = None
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
        t = (self.clock.elapsed() / 1000.0) % 16.0
        people = []

        # #1: önde, baretsiz -> 5. saniyede baret takar
        state1 = 'head' if t < 5 else 'helmet'
        if self.manual_override:
            state1 = self.manual_override
        people.append({'id': 1, 'state': state1,
                       'box': _box(200 + 30 * math.sin(t * 0.8), 0.34),
                       'frame_w': FRAME_W, 'frame_h': FRAME_H})

        # #2: orta mesafede baretli, sağa sola yürür
        people.append({'id': 2, 'state': 'helmet',
                       'box': _box(420 + 120 * math.sin(t * 0.5), 0.2),
                       'frame_w': FRAME_W, 'frame_h': FRAME_H})

        # #3: 3. saniyede uzaktan girer; önce bekleme, 7. saniyeden sonra baretsiz, 13'te çıkar
        if 3 < t < 13:
            state3 = 'pending' if t < 7 else 'head'
            people.append({'id': 3, 'state': state3,
                           'box': _box(320 - 40 * (t - 3), 0.10 + 0.01 * (t - 3)),
                           'frame_w': FRAME_W, 'frame_h': FRAME_H})

        self.twin.update_people(people)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    win = DemoWindow()
    win.show()
    sys.exit(app.exec_())
