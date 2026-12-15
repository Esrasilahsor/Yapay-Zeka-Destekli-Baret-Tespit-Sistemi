# -*- coding: utf-8 -*-
"""
==============================================================================
KİŞİ DOĞRULAMA KATMANI (PersonVerifier) — İki Aşamalı (Cascade) Tespit
==============================================================================
Sorun: Baret modeli bazen arka plandaki nesneleri (lamba, poster, top, kask
benzeri eşyalar) "kafa" ya da "baret" sanabilir. Bunlar sahte (hayalet)
ihlallere ve gereksiz alarmlara yol açar.

Çözüm: İkinci bir model (COCO ile eğitilmiş YOLOv8n "person" sınıfı) gerçek
insan vücutlarını bulur. Kafa/baret kutusunun merkezi bir insan kutusunun
içinde değilse bu tespit "hayalet" sayılır ve karar motoruna hiç gönderilmez.

Tasarım kararları:
  - Hafiflik : İnsan modeli her 3 karede bir, 320 piksel çözünürlükte çalışır;
               aradaki karelerde son sonuç kullanılır.
  - Güvenlik : Kafa kutusu kareyi büyük ölçüde kaplıyorsa (kişi kameraya çok
               yakın) doğrulama atlanır; gerçek bir ihlal asla elenmez.
  - Dayanıklılık: Model yüklenemezse (ör. internet yoksa ilk indirme olmaz)
               katman kendini devre dışı bırakır, sistem eskisi gibi çalışır.
==============================================================================
"""

import os
import threading
import time

PERSON_MODEL_NAME = "yolov8n.pt"   # Ultralytics resmi COCO modeli (ilk kullanımda indirilir, ~6 MB)
COCO_PERSON_CLASS = 0


class PersonVerifier:
    RUN_EVERY = 3            # İnsan modeli kaç karede bir çalışsın
    IMGSZ = 320              # İnsan modeli giriş çözünürlüğü (hız için düşük)
    PERSON_CONF = 0.30       # İnsan kutusu güven eşiği
    MAX_AGE_S = 0.6          # Son insan sonucunun geçerli sayılacağı süre
    CLOSE_UP_RATIO = 0.42    # Kafa kutusu kare yüksekliğinin bu oranını aşarsa doğrulama atlanır
    MARGIN_X = 0.15          # İnsan kutusunu yanlara doğru genişletme oranı
    MARGIN_TOP = 0.15        # Kafanın tepesi insan kutusunu biraz aşabilir

    def __init__(self, base_dir: str):
        self.base_dir = base_dir
        self.model = None
        self.ready = False
        self.failed = False
        self.error = ""
        self.filtered_total = 0
        self._persons = []
        self._last_run = 0.0
        self._frame_index = 0
        threading.Thread(target=self._load, daemon=True).start()

    # ------------------------------------------------------------------
    def _load(self):
        try:
            from ultralytics import YOLO
            local = os.path.join(self.base_dir, PERSON_MODEL_NAME)
            self.model = YOLO(local if os.path.exists(local) else PERSON_MODEL_NAME)
            self.ready = True
        except Exception as e:   # internet yok, dosya bozuk vb.
            self.failed = True
            self.error = str(e)

    @property
    def active(self) -> bool:
        """Elde güncel bir insan sonucu var mı?"""
        return self.ready and (time.time() - self._last_run) <= self.MAX_AGE_S

    def refresh(self, frame, device):
        """İnsan kutularını belirli aralıklarla günceller (her karede çağrılabilir)."""
        if not self.ready:
            return
        self._frame_index += 1
        if self._frame_index % self.RUN_EVERY != 1 and self.active:
            return
        try:
            results = self.model(frame, imgsz=self.IMGSZ, conf=self.PERSON_CONF,
                                 classes=[COCO_PERSON_CLASS], verbose=False, device=device)
            boxes = results[0].boxes if results else []
            self._persons = [tuple(map(float, b.xyxy[0].tolist())) for b in boxes]
            self._last_run = time.time()
        except Exception as e:
            self.ready = False
            self.failed = True
            self.error = str(e)

    # ------------------------------------------------------------------
    def _belongs_to_person(self, box, frame_h) -> bool:
        x1, y1, x2, y2 = box
        if (y2 - y1) >= frame_h * self.CLOSE_UP_RATIO:
            return True   # kameraya çok yakın kişi: insan modeli göremeyebilir, asla eleme
        cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
        for px1, py1, px2, py2 in self._persons:
            pw, ph = px2 - px1, py2 - py1
            if (px1 - pw * self.MARGIN_X) <= cx <= (px2 + pw * self.MARGIN_X) and \
                    (py1 - ph * self.MARGIN_TOP) <= cy <= (py1 + ph * 0.45):
                return True   # kafa, insan kutusunun üst bölgesinde
        return False

    def filter(self, detections, frame_h):
        """
        detections: [{'type', 'conf', 'box'}, ...]
        İnsan vücuduna ait olmayan kafa/baret tespitlerini eler.
        """
        if not self.active:
            return detections
        kept = [d for d in detections if self._belongs_to_person(d['box'], frame_h)]
        self.filtered_total += len(detections) - len(kept)
        return kept
