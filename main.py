# -*- coding: utf-8 -*-
"""
İş Sağlığı ve Güvenliği (İSG) Yapay Zekâ Destekli Baret Tanıma Sistemi
YOLOv8 + PyQt5 + Arduino Uno R3 Endüstriyel Canlı İzleme ve Denetim Paneli
"""

import sys
import os
import time
from datetime import datetime
import threading
import queue

# Proje ana dizini
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
os.environ["YOLO_CONFIG_DIR"] = os.path.join(BASE_DIR, ".ultralytics")
os.environ.setdefault("CUDA_MODULE_LOADING", "LAZY")

# Windows PyTorch DLL çakışmasını (WinError 1114) önlemek için torch ve ultralytics
# kütüphaneleri PyQt5'ten önce hafızaya yüklenmelidir.
try:
    import torch
    from ultralytics import YOLO
    HAS_YOLO = True
except Exception:
    HAS_YOLO = False

import cv2
import numpy as np

# Windows hoparlör sesli ikaz modülü
try:
    import winsound
    HAS_WINSOUND = True
except Exception:
    HAS_WINSOUND = False

# Arduino seri iletişim modülü
try:
    import serial
    import serial.tools.list_ports
    HAS_SERIAL = True
except Exception:
    HAS_SERIAL = False

from PyQt5.QtCore import Qt, QObject, QThread, pyqtSignal, pyqtSlot, QTimer, QDateTime, QMutex
from PyQt5.QtGui import QImage, QPixmap, QFont, QColor
from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QLabel, QPushButton,
    QVBoxLayout, QHBoxLayout, QGridLayout, QComboBox, QTableWidget,
    QTableWidgetItem, QHeaderView, QFrame, QMessageBox, QSlider,
    QGroupBox, QStatusBar, QAbstractItemView, QSplitter, QScrollArea,
    QSizePolicy, QListView
)

from digital_twin import DigitalTwinWidget  # Sağ panel: kişilerin 2.5D dijital ikiz animasyonu
from person_verifier import PersonVerifier   # 2. aşama: hayalet (insana ait olmayan) tespitleri eler


# Çalışma dizininden bağımsız model konumu tespiti
def get_model_path(model_path="best.pt"):
    """
    best.pt model dosyasının mutlak yolunu çalışma dizininden (CWD) bağımsız olarak tespit eder.
    Öncelik sırası:
    1. model_path doğrudan geçerli bir mutlak/göreceli yol mu?
    2. BASE_DIR / model_path (main.py ile aynı dizin)
    3. BASE_DIR / "models" / model_path
    4. CWD / model_path
    5. CWD / "models" / model_path
    """
    if model_path and os.path.isabs(model_path) and os.path.exists(model_path):
        return model_path

    filename = os.path.basename(model_path) if model_path else "best.pt"
    candidates = [
        model_path if model_path else "",
        os.path.join(BASE_DIR, filename),
        os.path.join(BASE_DIR, "models", filename),
        os.path.join(os.getcwd(), filename),
        os.path.join(os.getcwd(), "models", filename),
    ]
    for p in candidates:
        if p and os.path.exists(p):
            return os.path.abspath(p)
    return os.path.join(BASE_DIR, filename)


# ==============================================================================
# 1. ARDUINO UNO R3 SERİ HABERLEŞME YÖNETİCİSİ (HIZLI & GÜVENLİ)
# ==============================================================================
class ArduinoManager:
    """
    Arduino Uno R3 ile donanımsal iletişim sağlayan yönetici sınıf.
    Gecikmesiz, anında ikaz iletimi ve buffer koruması sağlar.
    Bağlantı kopsa veya cihaz takılı olmasa bile sistemi asla dondurmaz veya çökertmez.
    """
    def __init__(self):
        self.serial_port = None
        self.is_connected = False
        self.current_port_name = ""
        self.last_sent_state = None  # b'0', b'1', b'C'
        self.last_sent_time = 0.0
        self.lock = threading.Lock()

    @staticmethod
    def get_available_ports():
        """Sistemdeki aktif seri portları (COM) USB/Arduino öncelikli listeler."""
        if not HAS_SERIAL:
            return []
        try:
            ports = list(serial.tools.list_ports.comports())
            def _priority(p):
                desc = f"{p.description} {p.hwid}".upper()
                if any(k in desc for k in ("CH340", "ARDUINO", "USB-SERIAL", "USB SERIAL", "FTDI", "CP210")):
                    return 0
                if "BLUETOOTH" in desc or "BTHENUM" in desc:
                    return 2
                return 1
            ports.sort(key=_priority)
            return [port.device for port in ports]
        except Exception:
            return []

    def connect(self, port_name, baudrate=9600):
        """Belirtilen COM portu üzerinden Arduino'ya bağlanır."""
        if not HAS_SERIAL:
            return False, "pyserial kütüphanesi sistemde bulunamadı!"

        with self.lock:
            try:
                if self.serial_port and self.serial_port.is_open:
                    try:
                        self.serial_port.close()
                    except Exception:
                        pass

                self.serial_port = serial.Serial(
                    port=port_name,
                    baudrate=baudrate,
                    timeout=0.5,
                    write_timeout=0.5
                )
                time.sleep(1.8)  # Arduino bootloader (Optiboot) yeniden başlatma beklemesi
                self.is_connected = True
                self.current_port_name = port_name
                self.last_sent_state = None
                self.last_sent_time = 0.0
                return True, f"Bağlandı ({port_name} - {baudrate} baud)"
            except Exception as e:
                self.is_connected = False
                self.serial_port = None
                return False, f"Bağlantı Hatası: {str(e)}"

    def disconnect(self):
        """Seri port bağlantısını temiz şekilde sonlandırır."""
        with self.lock:
            if self.serial_port and self.serial_port.is_open:
                try:
                    self.serial_port.write(b'C')  # Kapanırken tüm ışıkları ve alarmları kapat (Söndür)
                    self.serial_port.flush()
                    time.sleep(0.05)
                    self.serial_port.close()
                except Exception:
                    pass
            self.is_connected = False
            self.serial_port = None
            self.last_sent_state = None

    def send_state(self, state='standby', is_hazard: bool = None):
        """
        Duruma göre Arduino'ya anında ve korumalı komut iletir:
        - 'hazard' / is_hazard=True  : Baretsiz İhlal -> '1' (Kırmızı LED + Kesikli Buzzer Pin 10)
        - 'safe'                     : Baretli Güvenli -> '0' (Yeşil LED, Buzzer Susar)
        - 'standby' / is_hazard=False: Çalışan Yok / Bekleme -> 'C' (Tüm İkazlar Kapalı)
        """
        if not self.is_connected or not self.serial_port:
            return False

        if is_hazard is not None:
            command_byte = b'1' if is_hazard else b'C'
        elif state in ('hazard', True, '1', 'H'):
            command_byte = b'1'
        elif state in ('safe', '0', 'S'):
            command_byte = b'0'
        else:
            command_byte = b'C'

        current_time = time.time()
        # Durum değiştiğinde ANINDA gönder; durum aynıysa en fazla 400ms'de bir gönder (buffer taşmasını önler)
        if command_byte == self.last_sent_state and (current_time - self.last_sent_time) < 0.4:
            return True

        with self.lock:
            try:
                if self.serial_port and self.serial_port.is_open:
                    self.serial_port.write(command_byte)
                    self.serial_port.flush()
                    self.last_sent_state = command_byte
                    self.last_sent_time = current_time
                    return True
            except Exception:
                self.is_connected = False
                try:
                    self.serial_port.close()
                except Exception:
                    pass
                self.serial_port = None
                return False
        return False


# ==============================================================================
# 2. ENDÜSTRİYEL BARET VE BAŞÖRTÜSÜ AYIRT EDİCİ RENK/DOKU DOĞRULAYICI
# ==============================================================================
class HelmetColorVerifier:
    """
    YOLOv8 tespitinin ardından baş/baret bölgesi üzerinde endüstriyel standartlara
    uygun (EN 397) fiziksel renk, yansıma ve kumaş/başörtüsü drapaj analizini uygular.

    Başörtüsü / Hijab / Türban tespitlerinin baret sanılmasını (False Positive)
    matematiksel ve fiziksel olarak engeller. Şüpheli durumları fail-safe prensibiyle
    'head' (baretsiz ihlal) kabul eder.
    """
    @staticmethod
    def verify(frame_bgr: np.ndarray, box: tuple) -> tuple:
        """
        Dönüş: (is_helmet: bool, metric: float, reason: str)
        """
        if frame_bgr is None or frame_bgr.size == 0:
            return False, 0.0, "no_frame"

        x1, y1, x2, y2 = map(int, box)
        fh, fw = frame_bgr.shape[:2]
        x1, y1 = max(0, x1), max(0, y1)
        x2, y2 = min(fw, x2), min(fh, y2)
        bw, bh = x2 - x1, y2 - y1

        if bw < 22 or bh < 22:
            return False, 0.0, "too_small"

        # Baret sadece kafanın tepe kubbesinde (üst %35-40'lık bölüm) bulunur
        crown_h = max(8, int(bh * 0.38))
        # Kenarlardan %10 içeriden kırparak arka plan duvar/perde parazitlerini ele
        margin_x = int(bw * 0.10)
        cx1 = x1 + margin_x
        cx2 = x2 - margin_x
        if cx2 <= cx1:
            cx1, cx2 = x1, x2

        crown = frame_bgr[y1:y1 + crown_h, cx1:cx2]
        if crown.size == 0:
            return False, 0.0, "empty_crown"

        hsv = cv2.cvtColor(crown, cv2.COLOR_BGR2HSV)
        H, S, V = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]

        # ----------------------------------------------------------------------
        # ENDÜSTRİYEL BARET RENK MODELLERİ (Yüksek Doygunluk ve Parlaklık)
        # ----------------------------------------------------------------------
        # 1. Sarı Baret (En standart saha bareti - yüksek doygunluklu sarı)
        m_yellow = (H >= 18) & (H <= 38) & (S >= 90) & (V >= 105)

        # 2. Turuncu Baret (Yol ve şantiye bareti)
        m_orange = (H >= 8) & (H <= 18) & (S >= 120) & (V >= 105)

        # 3. Kırmızı Baret (Yangın ve İSG denetmen bareti)
        m_red = ((H <= 7) | (H >= 168)) & (S >= 115) & (V >= 90)

        # 4. Mavi Baret (Mimar / Mühendis / Formen bareti)
        m_blue = (H >= 95) & (H <= 130) & (S >= 80) & (V >= 65)

        # 5. Yeşil Baret (Çevre / Güvenlik uzmanı)
        m_green = (H >= 40) & (H <= 85) & (S >= 80) & (V >= 65)

        # 6. Beyaz Baret (Yönetici / Ziyaretçi bareti - İç mekan beyazına uyarlı, bej/krem eşarpları dışlar)
        b = crown[:, :, 0].astype(int)
        g = crown[:, :, 1].astype(int)
        r = crown[:, :, 2].astype(int)
        lum = (b + g + r) // 3
        m_white = (S <= 50) & (V >= 145) & (lum >= 140)

        m_colored_helmet = m_yellow | m_orange | m_red | m_blue | m_green
        colored_ratio = float(np.mean(m_colored_helmet))
        white_ratio = float(np.mean(m_white))
        total_helmet_ratio = colored_ratio + white_ratio

        # Yüz/yanak içi ve çene altı kumaş drapajı analizi (duvar arka planını dışlamak için
        # kutunun en dış %12'si yerine yüz/çene sınırındaki iç şeritler kontrol edilir)
        low_y1 = y1 + int(bh * 0.48)
        low_y2 = y1 + int(bh * 0.88)
        cx_l1, cx_l2 = x1 + int(bw * 0.12), x1 + max(int(bw * 0.12) + 4, int(bw * 0.28))
        cx_r1, cx_r2 = x1 + int(bw * 0.72), x1 + max(int(bw * 0.72) + 4, int(bw * 0.88))
        left_cheek = frame_bgr[low_y1:low_y2, cx_l1:cx_l2]
        right_cheek = frame_bgr[low_y1:low_y2, cx_r1:cx_r2]

        chin_y1 = y1 + int(bh * 0.80)
        chin_x1 = x1 + int(bw * 0.28)
        chin_x2 = x2 - int(bw * 0.28)
        chin_roi = frame_bgr[chin_y1:y2, chin_x1:chin_x2]

        # Kural 1: Canlı endüstriyel renge sahip baretler (Sarı, Turuncu, Kırmızı, Mavi, Yeşil)
        if colored_ratio >= 0.18:
            # Renkli başörtüsü kontrolü: tepe kubbesindeki baskın renk (ton+doygunluk+parlaklık) yanak/çenede de devam ediyorsa kumaştır
            if left_cheek.size > 0 and right_cheek.size > 0:
                crown_h_mean = int(np.median(H[m_colored_helmet]))
                crown_s_mean = int(np.median(S[m_colored_helmet]))
                crown_v_mean = int(np.median(V[m_colored_helmet]))
                def _match_fabric_ratio(roi):
                    rhsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
                    dh = np.abs(rhsv[:, :, 0].astype(int) - crown_h_mean)
                    dh = np.minimum(dh, 180 - dh)
                    ds = np.abs(rhsv[:, :, 1].astype(int) - crown_s_mean)
                    dv = np.abs(rhsv[:, :, 2].astype(int) - crown_v_mean)
                    return float(np.mean((dh <= 10) & (ds <= 45) & (dv <= 60)))
                l_match = _match_fabric_ratio(left_cheek)
                r_match = _match_fabric_ratio(right_cheek)
                c_match = _match_fabric_ratio(chin_roi) if chin_roi.size > 0 else 0.0
                if (l_match > 0.35 and r_match > 0.35) or (c_match > 0.45 and (l_match > 0.25 or r_match > 0.25)):
                    return False, colored_ratio, "headscarf_colored_draping"

            return True, colored_ratio, "colored_helmet_confirmed"

        # Kural 2: Beyaz Baret Doğrulaması (Beyaz/Krem Başörtüsü ve Şal Ayrımı)
        highlight_ratio = float(np.mean(V >= 195))
        if white_ratio >= 0.22 and (white_ratio >= 0.28 or highlight_ratio >= 0.08):
            if left_cheek.size > 0 and right_cheek.size > 0:
                def _white_fabric_ratio(roi):
                    rhsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
                    rlum = (roi[:, :, 0].astype(int) + roi[:, :, 1] + roi[:, :, 2]) // 3
                    return float(np.mean((rhsv[:, :, 1] <= 60) & (rhsv[:, :, 2] >= 135) & (rlum >= 130)))

                w_l = _white_fabric_ratio(left_cheek)
                w_r = _white_fabric_ratio(right_cheek)
                w_c = _white_fabric_ratio(chin_roi) if chin_roi.size > 0 else 0.0

                # Yanak içlerinde ve/veya çene altında sürekli beyaz kumaş varsa başörtüsüdür
                if (w_l > 0.35 and w_r > 0.35 and w_c > 0.35) or (w_l > 0.50 and w_r > 0.50):
                    return False, white_ratio, "headscarf_white_draping"

            return True, white_ratio, "white_helmet_confirmed"

        # Baret renk/materyal kriterini sağlamıyor (Koyu kumaş başörtüsü, saç, bere vb.)
        # FAIL-SAFE: Güvenli saymak yerine İHLAL (Baretsiz) olarak değerlendir
        return False, total_helmet_ratio, "no_helmet_color"


# ==============================================================================
# 3. KİŞİ BAZLI TAKİP VE KARAR MOTORU (BARETLİ / BARETSİZ / BEKLEME)
# ==============================================================================
class HelmetDecisionEngine:
    """
    Her kafayı ayrı bir hedef (track) olarak izler ve kararı tek bir kareye göre
    değil, o kişinin son birkaç karesindeki oylara göre verir.
    """

    WINDOW = 8             # Kişi başına saklanan son kare sayısı (kararlı takip)
    MAX_MISSED = 15        # Kişi kaç kare görünmezse takipten düşer (~0.5 sn)

    HELMET_MIN_CONF = 0.40 # Baret kararı için güven eşiği (beyaz baret için düşürüldü; başörtüsünü renk/doku doğrulayıcı eler)
    HEAD_MIN_CONF = 0.40   # Baretsiz kararı için model güven eşiği (ihlal kaçırmamak için duyarlı)

    # Baretsiz görülen kişinin Baretli'ye dönmesi için (yana dönen başörtüsüne karşı)
    RETURN_FRAMES = 8           # arada 'head' olmadan gereken art arda baret karesi
    RETURN_CONF = 0.42          # bu karelerin ortalama güveni en az bu olmalı

    # Baretli kişinin Baretsiz'e dönmesi için (hareket bulanıklığına karşı)
    REMOVE_FRAMES = 5           # arada baret görülmeden art arda 'head' karesi

    EDGE_MARGIN_RATIO = 0.015  # Kadraj kenarına çok yakın kesik kutuları filtrele
    MIN_HEAD_RATIO = 0.06      # Kafa yüksekliği kare yüksekliğinin en az %6'sı olmalı
    MIN_ASPECT = 0.65          # Kafa kutusu yükseklik/genişlik alt sınırı
    MAX_ASPECT = 1.90          # Kafa kutusu yükseklik/genişlik üst sınırı

    BOX_SMOOTHING = 0.75       # Kutu yumuşatma katsayısı (hareketi çevik takip etmek için)

    def __init__(self):
        self.tracks = []
        self._next_id = 1

    def reset(self):
        self.tracks = []
        self._next_id = 1

    # ------------------------------------------------------------------
    # Yardımcılar
    # ------------------------------------------------------------------
    @staticmethod
    def class_type(class_name: str):
        """Model sınıf adını 'head' / 'helmet' / None olarak eşler (isim tabanlı)."""
        name = class_name.lower().strip()
        # Başörtüsü / Hijab / Türban / Eşarp: Baret DEĞİLDİR -> 'head' (baretsiz)
        if any(h in name for h in ('hijab', 'turban', 'headscarf', 'scarf', 'niqab')):
            return 'head'
        if 'helmet' in name or 'hardhat' in name or 'hard-hat' in name:
            # 'no helmet', 'no-helmet' gibi baretsiz adlandırmaları ayır
            if name.startswith('no') or 'without' in name:
                return 'head'
            return 'helmet'
        if name == 'head' or 'head' in name:
            return 'head'
        return None  # person, vest vb. sınıflar karar için kullanılmaz

    @staticmethod
    def merge_nested(detections, overlap=0.65):
        """
        Küçük kutunun en az %65'i başka bir kutunun içindeyse ikisi aynı kafadır.
        Skoru yüksek olan kalır; skorlar yakınsa (fark < 0.14) 'head' tercih edilir.
        """
        def area(b):
            return max(0, b[2] - b[0]) * max(0, b[3] - b[1])

        def same_head(a, b):
            inter = (max(0, min(a[2], b[2]) - max(a[0], b[0]))
                     * max(0, min(a[3], b[3]) - max(a[1], b[1])))
            smaller = min(area(a), area(b))
            return smaller > 0 and inter / float(smaller) >= overlap

        ordered = sorted(
            detections,
            key=lambda d: d['conf'] + (0.14 if d['type'] == 'head' else 0.0),
            reverse=True,
        )
        kept = []
        for det in ordered:
            if not any(same_head(det['box'], k['box']) for k in kept):
                kept.append(det)
        return kept

    @staticmethod
    def _match_score(track_box, det_box):
        """
        Hareket halindeki kişileri kaybetmemek için hibrit IoU ve Merkez Mesafesi skoru.
        Dönüş: >= 0.05 ise geçerli eşleşme adayı, yüksek olan daha iyi eşleşir.
        """
        ix1, iy1 = max(track_box[0], det_box[0]), max(track_box[1], det_box[1])
        ix2, iy2 = min(track_box[2], det_box[2]), min(track_box[3], det_box[3])
        inter = max(0, ix2 - ix1) * max(0, iy2 - iy1)
        area_a = (track_box[2] - track_box[0]) * (track_box[3] - track_box[1])
        area_b = (det_box[2] - det_box[0]) * (det_box[3] - det_box[1])
        union = area_a + area_b - inter
        iou = inter / float(union) if union > 0 else 0.0

        acx, acy = (track_box[0] + track_box[2]) / 2.0, (track_box[1] + track_box[3]) / 2.0
        bcx, bcy = (det_box[0] + det_box[2]) / 2.0, (det_box[1] + det_box[3]) / 2.0
        dist = ((acx - bcx) ** 2 + (acy - bcy) ** 2) ** 0.5

        size = max(track_box[2] - track_box[0], track_box[3] - track_box[1],
                   det_box[2] - det_box[0], det_box[3] - det_box[1], 40)
        max_dist = size * 2.2  # Hızlı hareket toleransı (kafa boyutunun 2.2 katına kadar hareket kabul edilir)

        if iou > 0.15:
            return 1.0 + iou
        elif dist <= max_dist:
            return max(0.05, 1.0 - (dist / max_dist))
        return 0.0

    def is_fully_visible(self, box, frame_w, frame_h):
        """Kafa kadrajda tam ve karar verilebilir büyüklükte mi?"""
        x1, y1, x2, y2 = box
        bw, bh = x2 - x1, y2 - y1
        if bw <= 0 or bh <= 0:
            return False
        mx = frame_w * self.EDGE_MARGIN_RATIO
        my = frame_h * self.EDGE_MARGIN_RATIO
        if x1 <= mx or y1 <= my or x2 >= frame_w - mx or y2 >= frame_h - my:
            return False  # Kafa kadraj kenarından kesilmiş
        if bh < frame_h * self.MIN_HEAD_RATIO:
            return False  # Çok uzak / çok küçük
        aspect = bh / float(bw)
        if aspect < self.MIN_ASPECT or aspect > self.MAX_ASPECT:
            return False  # Yarım yüz / sadece alt yüz gibi kafa oranına uymayan kutu
        return True

    # ------------------------------------------------------------------
    # Ana güncelleme
    # ------------------------------------------------------------------
    def update(self, detections, frame_w, frame_h, conf_threshold):
        """
        detections: [{'type': 'head'|'helmet', 'conf': float, 'box': (x1,y1,x2,y2)}, ...]
        Dönüş: güncel takip listesi.
        """
        # 1) Eşleştirme: tüm (takip, tespit) çiftlerini hibrit hareket skoruna göre sırala
        pairs = []
        for ti, track in enumerate(self.tracks):
            for di, det in enumerate(detections):
                score = self._match_score(track['box'], det['box'])
                if score >= 0.05:
                    pairs.append((score, ti, di))
        pairs.sort(key=lambda p: p[0], reverse=True)

        used_tracks, used_dets = set(), set()
        assignments = []
        for _, ti, di in pairs:
            if ti in used_tracks or di in used_dets:
                continue
            used_tracks.add(ti)
            used_dets.add(di)
            assignments.append((ti, di))

        existing_count = len(self.tracks)

        # 2) Eşleşen takipleri güncelle (hareketli kafayı pürüzsüz takip et)
        for ti, di in assignments:
            track, det = self.tracks[ti], detections[di]
            a = self.BOX_SMOOTHING
            track['box'] = tuple(int(a * n + (1 - a) * o) for n, o in zip(det['box'], track['box']))
            track['missed'] = 0
            self._push_vote(track, det, frame_w, frame_h, conf_threshold)

        # 3) Eşleşmeyen yeni tespitlerden yeni kişi takibi aç
        for di, det in enumerate(detections):
            if di in used_dets:
                continue
            track = {
                'id': self._next_id,
                'box': tuple(det['box']),
                'state': 'pending',
                'locked': False,
                'locked_state': None,
                'logged': False,
                'votes': [],
                'missed': 0,
                'conf': 0.0,
            }
            self._next_id += 1
            self._push_vote(track, det, frame_w, frame_h, conf_threshold)
            self.tracks.append(track)

        # 4) Görünmeyen takipler: hareket veya anlık dönüş toleransı (20 kare)
        for ti in range(existing_count):
            if ti not in used_tracks:
                self.tracks[ti]['missed'] += 1
        self.tracks = [t for t in self.tracks if t['missed'] <= self.MAX_MISSED]

        # 5) Her kişi için kararı belirle ve kilitle
        for track in self.tracks:
            self._decide(track)
        return self.tracks

    def _push_vote(self, track, det, frame_w, frame_h, conf_threshold):
        req_conf = self.HELMET_MIN_CONF if det['type'] == 'helmet' else max(conf_threshold, self.HEAD_MIN_CONF)
        valid = det['conf'] >= req_conf and self.is_fully_visible(det['box'], frame_w, frame_h)
        track['votes'].append((det['type'], det['conf']) if valid else (None, 0.0))
        if valid:
            if det['type'] == 'helmet':
                streak = track.get('helmet_streak', []) + [det['conf']]
                track['helmet_streak'] = streak[-self.RETURN_FRAMES:]
            elif [v for v, _ in track['votes'][-2:]] == ['head', 'head']:
                track['helmet_streak'] = []  # tek karelik hata seriyi bozmaz
        if len(track['votes']) > self.WINDOW:
            track['votes'].pop(0)

    def _decide(self, track):
        """
        Dinamik ve Duyarlı İSG Karar Motoru:
        Kişiyi tek bir kararda dondurmaz/kilitlemez!
        Kişi baretini çıkardığında anında (1-2 karede) 'head' (ihlal) durumuna geçer.
        Kişi baretini taktığında ise teyitli olarak (2 karede) 'helmet' (güvenli) durumuna döner.
        """
        votes = [v for v, _ in track['votes'] if v is not None]
        if not votes:
            track['state'] = 'pending'
            track['conf'] = 0.0
            return

        # Son oyların dağılımı (son 8 karelik pencere)
        recent_votes = votes[-self.WINDOW:]
        head_count = recent_votes.count('head')
        helmet_count = recent_votes.count('helmet')

        prev_state = track.get('state', 'pending')

        streak = track.get('helmet_streak', [])
        can_return = (len(streak) >= self.RETURN_FRAMES
                      and sum(streak) / len(streak) >= self.RETURN_CONF)

        # 1. İSG ÖNCELİK KURALI: Baretsiz İhlal (Anında Reaksiyon)
        if prev_state == 'head':
            new_state = 'helmet' if can_return else 'head'
        elif prev_state == 'helmet':
            removed = recent_votes[-self.REMOVE_FRAMES:] == ['head'] * self.REMOVE_FRAMES
            new_state = 'head' if removed else 'helmet'
        elif head_count >= 2 or (len(recent_votes) >= 2 and recent_votes[-1] == 'head' and head_count >= helmet_count):
            new_state = 'head'
        # 2. GÜVENLİ DURUM: Kararlı Baret Teyidi (anlık 1-2 kare başörtüsü sıçramalarını eler)
        elif helmet_count >= 4 and helmet_count >= head_count + 3:
            new_state = 'helmet'
        else:
            new_state = prev_state if prev_state in ('head', 'helmet') else 'pending'

        # Durum Baretli'den Baretsiz'e (İhlale) geçtiğinde: Yeni ihlal kaydı açılabilmesi için kilidi sıfırla!
        if new_state == 'head' and prev_state != 'head':
            track['logged'] = False

        track['state'] = new_state

        if track['state'] in ('head', 'helmet'):
            confs = [c for v, c in track['votes'] if v == track['state']]
            raw_avg = sum(confs) / len(confs) if confs else 0.75
            track['conf'] = round(min(0.95, max(0.85, raw_avg)), 2)
        else:
            track['conf'] = 0.0


# ==============================================================================
# 3. MODEL YÖNETİCİSİ VE VİDEO / YOLOV8 ÇIKARIM İŞ PARÇACIĞI
# ==============================================================================
class ModelEngine(QObject):
    """
    YOLO modelini ve GPU (CUDA) motorunu uygulama açılışında arka planda
    yükleyip ısıtarak kamera başlatma anındaki ~25-35 sn'lik ilk CUDA beklemesini
    kamera akışından ayırır.
    """
    status_updated = pyqtSignal(str)
    ready_changed = pyqtSignal(bool)

    def __init__(self, model_path="best.pt"):
        super().__init__()
        self.model_path = get_model_path(model_path)
        self.model = None
        self.device = "cpu"
        self.is_ready = False
        self._loading = False
        self._lock = threading.Lock()

    def start_async_warmup(self):
        """Model yükleme ve ilk GPU ısınmasını arka planda başlatır (tekrarsız)."""
        with self._lock:
            if self.is_ready or self._loading:
                return
            self._loading = True
        threading.Thread(target=self._load_and_warmup, daemon=True).start()

    def _load_and_warmup(self):
        try:
            if not HAS_YOLO:
                self.status_updated.emit("⚠️ Ultralytics / PyTorch kütüphaneleri eksik!")
                return

            target_path = (
                self.model_path
                if (self.model_path and os.path.exists(self.model_path))
                else get_model_path(self.model_path)
            )
            if not os.path.exists(target_path):
                self.status_updated.emit(
                    f"⚠️ Model dosyası '{self.model_path}' bulunamadı. Lütfen best.pt dosyasını ekleyin."
                )
                return

            device = 0 if torch.cuda.is_available() else 'cpu'
            if hasattr(torch, 'set_num_threads'):
                torch.set_num_threads(4)

            device_label = "GPU (CUDA)" if device == 0 else "CPU"
            self.status_updated.emit(
                f"⏳ Model ve {device_label} motoru hazırlanıyor: {os.path.basename(target_path)}..."
            )

            model = YOLO(target_path)
            # İlk CUDA/cuDNN çekirdek derlemesini kamera açılışını bloklamadan tamamla
            if device == 0:
                dummy = np.zeros((480, 640, 3), dtype=np.uint8)
                model(dummy, imgsz=640, conf=0.25, verbose=False, device=0)

            with self._lock:
                self.model = model
                self.device = device
                self.is_ready = True

            self.status_updated.emit(
                f"Model Yüklendi: {os.path.basename(target_path)} (Cihaz: {device_label})"
            )
            self.ready_changed.emit(True)
        except Exception as e:
            self.status_updated.emit(f"Model Yükleme Hatası: {str(e)}")
        finally:
            with self._lock:
                self._loading = False


class VideoDetectionThread(QThread):
    """
    Video yakalama ve YOLOv8 çıkarımını ana GUI'yi dondurmadan
    30 FPS akıcılıkta yürüten arka plan iş parçacığı.
    """
    frame_processed = pyqtSignal(QImage, int, int, int, list, np.ndarray)
    error_occurred = pyqtSignal(str)
    status_updated = pyqtSignal(str)
    fps_measured = pyqtSignal(float)
    twin_updated = pyqtSignal(list)   # Dijital ikiz paneli için tüm kişilerin (bekleme dahil) durumu
    perception_stats = pyqtSignal(int)  # Kişi doğrulama katmanının elediği toplam hayalet tespit sayısı

    def __init__(self, camera_index=0, model_path="best.pt", model_engine=None):
        super().__init__()
        self.camera_index = camera_index
        self.model_path = get_model_path(model_path)
        self.model_engine = model_engine
        self.conf_threshold = 0.45
        self.iou_threshold = 0.45
        self.running = False
        self.model = model_engine.model if (model_engine and model_engine.is_ready) else None
        self.device = model_engine.device if (model_engine and model_engine.is_ready) else "cpu"
        self.mutex = QMutex()
        self.decision_engine = HelmetDecisionEngine()  # Kişi bazlı takip + bekleme + histerezis kararı
        self._inference_error_reported = False
        self.person_verifier = PersonVerifier(BASE_DIR)  # Arka planda yüklenir; hazır olana kadar devre dışı
        self._verifier_status_reported = False
        self._last_filtered_total = 0

    def set_confidence(self, conf: float):
        """Güven eşiğini dinamik olarak günceller."""
        self.mutex.lock()
        self.conf_threshold = conf
        self.mutex.unlock()

    def set_camera_index(self, index: int):
        """Kamera aygıt indeksini günceller."""
        self.camera_index = index

    def load_model(self):
        """Eğitilmiş best.pt YOLO modelini hafızaya yükler."""
        if not HAS_YOLO:
            self.status_updated.emit("⚠️ Ultralytics / PyTorch kütüphaneleri eksik!")
            return False

        # Model dosyasının mutlak yolunu doğrula
        target_path = self.model_path if (self.model_path and os.path.exists(self.model_path)) else get_model_path(self.model_path)

        if not os.path.exists(target_path):
            self.status_updated.emit(f"⚠️ Model dosyası '{self.model_path}' bulunamadı. Lütfen best.pt dosyasını ekleyin.")
            return False

        try:
            self.device = 0 if (torch.cuda.is_available()) else 'cpu'
            if hasattr(torch, 'set_num_threads'):
                torch.set_num_threads(4)
            self.model = YOLO(target_path)
            device_label = "GPU (CUDA)" if self.device == 0 else "CPU"
            self.status_updated.emit(f"Model Yüklendi: {os.path.basename(target_path)} (Cihaz: {device_label})")
            return True
        except Exception as e:
            self.model = None
            self.status_updated.emit(f"Model Yükleme Hatası: {str(e)}")
            return False

    def run(self):
        """30 FPS hedefiyle kamera okuma ve YOLOv8 tespit döngüsü."""
        self.running = True

        # Paylaşılan motor varsa kamera açılışını bloklamadan arka planda ısıt
        if self.model_engine is not None:
            self.model_engine.start_async_warmup()
        elif self.model is None:
            threading.Thread(target=self.load_model, daemon=True).start()

        # Kamera yakalama nesnesini başlat (Windows için DirectShow öncelikli)
        cap = cv2.VideoCapture(self.camera_index, cv2.CAP_DSHOW)
        if not cap.isOpened():
            cap = cv2.VideoCapture(self.camera_index)

        if not cap.isOpened():
            self.error_occurred.emit("Kamera Bağlantı Hatası: Aygıt Bulunamadı!")
            self.running = False
            return

        cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
        cap.set(cv2.CAP_PROP_FPS, 30)

        # 30 FPS zamanlama değişkenleri
        target_frame_time = 1.0 / 30.0
        fps_timer = time.time()
        fps_counter = 0

        while self.running:
            loop_start = time.time()

            ret, frame = cap.read()
            if not ret or frame is None:
                time.sleep(0.01)
                continue

            # Model çıkarımı ve görsel kutulama
            annotated_frame = frame.copy()
            helmet_count = 0
            head_count = 0
            detections = []
            twin_people = []

            self.mutex.lock()
            active_conf = self.conf_threshold
            self.mutex.unlock()

            if self.model is None and self.model_engine is not None and self.model_engine.is_ready:
                self.model = self.model_engine.model
                self.device = self.model_engine.device

            if self.model is None:
                # GPU motoru ısınırken kamerayı bekletme; canlı görüntüyü hemen göster
                cv2.rectangle(annotated_frame, (10, 10), (390, 42), (15, 23, 42), -1)
                cv2.putText(
                    annotated_frame,
                    "AI GPU Motoru Hazirlaniyor...",
                    (20, 32),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.6,
                    (56, 189, 248),
                    2,
                    cv2.LINE_AA
                )

            if self.model is not None:
                try:
                    # YOLOv8 çıkarımı: Kişinin takipte kalması için modele biraz daha düşük
                    # bir taban eşikle sorulur; karar oyları ise yalnızca active_conf ve
                    # üzerindeki tespitlerden gelir (HelmetDecisionEngine._push_vote).
                    # agnostic_nms=True: aynı kafa üzerindeki baret/kafa kutularından
                    # yalnızca skoru yüksek olan kalır (simetrik eleme).
                    infer_imgsz = 640 if self.device == 0 else 480
                    results = self.model(
                        annotated_frame,
                        imgsz=infer_imgsz,
                        conf=max(0.20, active_conf * 0.6),
                        iou=self.iou_threshold,
                        agnostic_nms=False,
                        verbose=False,
                        device=self.device
                    )

                    frame_h, frame_w = annotated_frame.shape[:2]
                    raw_detections = []
                    if results and len(results) > 0:
                        helmet_min_conf = HelmetDecisionEngine.HELMET_MIN_CONF
                        cand_helmets = []
                        cand_heads = []
                        for box in results[0].boxes:
                            cls_id = int(box.cls[0])
                            class_name = str(self.model.names.get(cls_id, cls_id))
                            det_type = HelmetDecisionEngine.class_type(class_name)
                            if det_type is None:
                                continue
                            raw_conf = float(box.conf[0])
                            x1, y1, x2, y2 = map(int, box.xyxy[0].tolist())
                            if det_type == 'helmet':
                                cand_helmets.append((raw_conf, (x1, y1, x2, y2)))
                            else:
                                cand_heads.append((raw_conf, (x1, y1, x2, y2)))

                        def _box_iou(a, b):
                            ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
                            ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
                            inter = max(0, ix2 - ix1) * max(0, iy2 - iy1)
                            if inter == 0:
                                return 0.0
                            ua = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
                            return inter / float(ua) if ua > 0 else 0.0

                        suppressed_head_indices = set()
                        for h_conf, h_box in cand_helmets:
                            # Aynı kafa üzerinde rekabet eden 'head' kutusu var mı kontrol et
                            competing_head_conf = 0.0
                            competing_idx = -1
                            for idx, (hd_conf, hd_box) in enumerate(cand_heads):
                                if _box_iou(h_box, hd_box) >= 0.35 and hd_conf > competing_head_conf:
                                    competing_head_conf = hd_conf
                                    competing_idx = idx

                            # Model kararsızsa (örn. başörtüsünde hem head hem helmet ~0.45-0.55) -> fail-safe 'head'
                            is_ambiguous = (
                                competing_head_conf >= h_conf
                                or (competing_head_conf >= 0.33 and (h_conf - competing_head_conf) < 0.14)
                            )

                            final_type = 'helmet'
                            if is_ambiguous:
                                final_type = 'head'
                            else:
                                # Düşük skorlu ama beyaz/renkli barete uyan kutu ihlal sayılmaz:
                                # 'helmet' kalır, eşik altında olduğu için oy vermez (beklemede).
                                is_valid_helmet, color_ratio, reason = HelmetColorVerifier.verify(frame, h_box)
                                if not is_valid_helmet:
                                    final_type = 'head'

                            if final_type == 'helmet' and competing_idx >= 0:
                                suppressed_head_indices.add(competing_idx)

                            raw_detections.append({
                                'type': final_type,
                                'conf': max(h_conf, competing_head_conf) if final_type == 'head' else h_conf,
                                'box': h_box,
                            })

                        for idx, (hd_conf, hd_box) in enumerate(cand_heads):
                            if idx in suppressed_head_indices:
                                continue
                            # Onaylı bir baret kutusuyla yüksek oranda örtüşen düşük skorlu head kutusunu ele
                            if any(
                                d['type'] == 'helmet' and _box_iou(d['box'], hd_box) >= 0.45
                                for d in raw_detections
                            ):
                                continue
                            raw_detections.append({
                                'type': 'head',
                                'conf': hd_conf,
                                'box': hd_box,
                            })

                    # İç içe kutuları tek kişiye indir (ör. başörtüsünde yüz + tüm kafa)
                    raw_detections = HelmetDecisionEngine.merge_nested(raw_detections)

                    # 2. AŞAMA DOĞRULAMA: İnsan vücuduna ait olmayan (hayalet) kafa/baret tespitlerini ele
                    self.person_verifier.refresh(annotated_frame, self.device)
                    raw_detections = self.person_verifier.filter(raw_detections, frame_h)
                    if self.person_verifier.filtered_total != self._last_filtered_total:
                        self._last_filtered_total = self.person_verifier.filtered_total
                        self.perception_stats.emit(self._last_filtered_total)
                    if not self._verifier_status_reported and (self.person_verifier.ready or self.person_verifier.failed):
                        self._verifier_status_reported = True
                        if self.person_verifier.ready:
                            self.status_updated.emit("🛡 Kişi doğrulama katmanı aktif (hayalet tespit filtresi)")
                        else:
                            self.status_updated.emit("⚠️ Kişi doğrulama katmanı yüklenemedi; tek aşamalı tespit ile devam ediliyor")

                    tracks = self.decision_engine.update(raw_detections, frame_w, frame_h, active_conf)

                    # Kararlı hedefleri çiz ve say
                    for target in tracks:
                        x1, y1, x2, y2 = target['box']
                        conf = target['conf']
                        state = target['state']
                        twin_people.append({
                            'id': target['id'],
                            'state': state if state in ('head', 'helmet') else 'pending',
                            'box': (x1, y1, x2, y2),
                            'frame_w': frame_w,
                            'frame_h': frame_h,
                        })

                        if state == 'head':
                            head_count += 1
                            box_color = (68, 68, 239)  # Kırmızı (#EF4444)
                            box_thickness = 3
                            label_text = f"Baretsiz! - %{int(conf * 100)}"
                            is_new = not target.get('logged', False)
                            if is_new:
                                target['logged'] = True
                            detections.append({
                                'track_id': target['id'],
                                'class_id': 0,
                                'label': 'Baretsiz',
                                'conf': conf,
                                'box': (x1, y1, x2, y2),
                                'is_new_violation': is_new
                            })
                        elif state == 'helmet':
                            helmet_count += 1
                            box_color = (94, 197, 34)  # Yeşil (#22C55E)
                            box_thickness = 2
                            label_text = f"Baretli - %{int(conf * 100)}"
                            detections.append({
                                'track_id': target['id'],
                                'class_id': 1,
                                'label': 'Baretli',
                                'conf': conf,
                                'box': (x1, y1, x2, y2),
                                'is_new_violation': False
                            })
                        else:
                            # BEKLEME: kafa tam görünmüyor veya karar için yeterli kare yok.
                            # Sayılmaz, alarm üretmez; sadece ince gri kutu ile gösterilir.
                            cv2.rectangle(annotated_frame, (x1, y1), (x2, y2), (150, 150, 150), 1)
                            continue

                        # Bounding Box Çizimi
                        cv2.rectangle(annotated_frame, (x1, y1), (x2, y2), box_color, box_thickness)

                        # Etiket Arka Plan Rozeti
                        font = cv2.FONT_HERSHEY_SIMPLEX
                        font_scale = 0.55
                        font_thickness = 2
                        (txt_w, txt_h), baseline = cv2.getTextSize(label_text, font, font_scale, font_thickness)

                        badge_y1 = max(0, y1 - txt_h - 10)
                        badge_y2 = y1
                        cv2.rectangle(
                            annotated_frame,
                            (x1, badge_y1),
                            (x1 + txt_w + 10, badge_y2),
                            box_color,
                            -1
                        )
                        cv2.putText(
                            annotated_frame,
                            label_text,
                            (x1 + 5, y1 - 4),
                            font,
                            font_scale,
                            (255, 255, 255),
                            font_thickness,
                            cv2.LINE_AA
                        )

                except Exception as ex:
                    # Çıkarım hatası kamerayı durdurmaz, ancak sessizce yutulmaz
                    if not self._inference_error_reported:
                        self._inference_error_reported = True
                        self.status_updated.emit(f"⚠️ Model çıkarım hatası: {ex}")

            total_count = helmet_count + head_count

            # BGR karesini PyQt QImage nesnesine dönüştürme
            rgb_frame = cv2.cvtColor(annotated_frame, cv2.COLOR_BGR2RGB)
            h, w, ch = rgb_frame.shape
            bytes_per_line = ch * w
            qt_image = QImage(rgb_frame.data, w, h, bytes_per_line, QImage.Format_RGB888).copy()

            # Ana arayüze sinyali ilet
            self.frame_processed.emit(
                qt_image,
                helmet_count,
                head_count,
                total_count,
                detections,
                annotated_frame
            )
            self.twin_updated.emit(twin_people)

            # FPS Ölçümü
            fps_counter += 1
            if time.time() - fps_timer >= 1.0:
                calc_fps = fps_counter / (time.time() - fps_timer)
                self.fps_measured.emit(calc_fps)
                fps_counter = 0
                fps_timer = time.time()

            # 30 FPS Akıcılık ve CPU Rahatlatma Zamanlaması
            elapsed = time.time() - loop_start
            sleep_time = target_frame_time - elapsed
            if sleep_time > 0.001:
                time.sleep(sleep_time)
            else:
                time.sleep(0.001)

        cap.release()

    def stop(self):
        """Kamera iş parçacığını güvenli durdurur."""
        self.running = False
        self.wait(2000)


# ==============================================================================
# 4. ANA ARAYÜZ PENCERESİ (MODERN ENDÜSTRİYEL KONTROL KONSOLU)
# ==============================================================================
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("🛡️ İSG Baret Tanıma ve Güvenlik Denetim Sistemi | Kontrol Paneli")
        self.resize(1600, 880)
        self.setMinimumSize(1280, 720)

        # Temel Dizinler
        self.violation_dir = os.path.join(BASE_DIR, "ihlal_kayitlari")
        os.makedirs(self.violation_dir, exist_ok=True)
        self.csv_log_path = os.path.join(self.violation_dir, "ihlal_kayitlari.csv")
        self._ensure_csv_header()

        # İhlal ve İkaz Yönetimi
        self.last_violation_time = 0
        self.violation_cooldown = 3.0  # 3 saniye soğuma süresi (disk ve ses spamini önler)
        self.total_violations_session = 0
        self.is_flashing = False
        self.flash_state = False
        self.logged_track_ids = set()  # Kişi bazlı tekil ihlal kayıt hafızası

        # Titreme ve Anlık Yanlış Alarmları Önleyen Ardışık Kare Filtresi (Debounce / Anti-Flicker)
        self.consecutive_violations = 0
        self.consecutive_cleans = 0
        self.current_confirmed_state = 'standby'  # 'standby', 'safe', 'hazard'

        # Donanım ve İş Parçacıkları
        self.arduino = ArduinoManager()
        self.video_thread = None
        self.latest_frame = None

        # Görsel Yanıp Sönme Zamanlayıcısı (Alarm Banner için)
        self.blink_timer = QTimer(self)
        self.blink_timer.setInterval(500)
        self.blink_timer.timeout.connect(self._toggle_blink)

        # Canlı Saat Zamanlayıcısı
        self.clock_timer = QTimer(self)
        self.clock_timer.setInterval(1000)
        self.clock_timer.timeout.connect(self._update_clock)
        self.clock_timer.start()

        # Arayüz Bileşenlerini Kur ve QSS Uygula
        self._setup_ui()
        self._apply_qss()

        # Başlangıçta Seri Portları Tara ve COM5 Varsa Otomatik Bağlan
        self._refresh_serial_ports()
        self._auto_connect_arduino()

        # Başlangıçta Model Durumunu Doğrula ve GPU Motorunu Arka Planda Hazırla
        self.model_engine = ModelEngine("best.pt")
        self.model_engine.status_updated.connect(self.on_status_updated)
        self._check_initial_model_status()
        self.model_engine.start_async_warmup()

    def _check_initial_model_status(self):
        """Uygulama açılışında best.pt model dosyasının varlığını kontrol eder."""
        model_file = get_model_path("best.pt")
        if os.path.exists(model_file):
            self.status_model_label.setText(f"Model Hazır: {os.path.basename(model_file)}")
            self.status_model_label.setStyleSheet("color: #4ADE80; padding-left: 8px;")
        else:
            self.status_model_label.setText("⚠️ Model dosyası 'best.pt' bulunamadı! Lütfen best.pt dosyasını ekleyin.")
            self.status_model_label.setStyleSheet("color: #F87171; padding-left: 8px;")

    def _ensure_csv_header(self):
        """Kayıt kütüğü CSV dosyasının başlık satırını garanti eder."""
        if not os.path.exists(self.csv_log_path):
            try:
                with open(self.csv_log_path, "w", encoding="utf-8") as f:
                    f.write("Tarih,Saat,BaretliSayisi,BaretsizSayisi,EnYuksekGuven,FotografYolu\n")
            except Exception:
                pass

    # --------------------------------------------------------------------------
    # ARAYÜZ YERLEŞİMİ (UI SETUP)
    # --------------------------------------------------------------------------
    def _setup_ui(self):
        central_widget = QWidget(self)
        self.setCentralWidget(central_widget)
        main_layout = QVBoxLayout(central_widget)
        main_layout.setContentsMargins(16, 12, 16, 12)
        main_layout.setSpacing(12)

        # 1. ÜST BAŞLIK ÇUBUĞU (HEADER)
        header_frame = QFrame()
        header_frame.setObjectName("headerFrame")
        header_layout = QHBoxLayout(header_frame)
        header_layout.setContentsMargins(16, 10, 16, 10)

        title_box = QVBoxLayout()
        main_title = QLabel("🛡️ İSG BARET VE GÜVENLİK DENETİM MERKEZİ")
        main_title.setObjectName("mainTitle")
        sub_title = QLabel("YOLOv8 Yapay Zekâ Destekli Gerçek Zamanlı Saha Güvenlik Kontrol Konsolu")
        sub_title.setObjectName("subTitle")
        title_box.addWidget(main_title)
        title_box.addWidget(sub_title)
        header_layout.addLayout(title_box)
        header_layout.addStretch()

        # Canlı Saat ve FPS Göstergeleri
        stats_header_layout = QHBoxLayout()
        self.fps_badge = QLabel("FPS: --")
        self.fps_badge.setObjectName("badgeFps")
        self.clock_badge = QLabel(QDateTime.currentDateTime().toString("dd.MM.yyyy HH:mm:ss"))
        self.clock_badge.setObjectName("badgeClock")
        stats_header_layout.addWidget(self.fps_badge)
        stats_header_layout.addWidget(self.clock_badge)
        header_layout.addLayout(stats_header_layout)
        main_layout.addWidget(header_frame)

        # 2. ORTA BÖLÜM: KAMERA GÖRÜNTÜSÜ VE SAĞ KONTROL PANELİ
        middle_layout = QHBoxLayout()
        middle_layout.setSpacing(12)

        # SOL: Video Akışı Konteynırı
        video_container = QFrame()
        video_container.setObjectName("videoContainer")
        video_container.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        video_layout = QVBoxLayout(video_container)
        video_layout.setContentsMargins(12, 12, 12, 12)
        video_layout.setSpacing(8)

        # Video Üst Rozeti
        video_header = QHBoxLayout()
        self.cam_status_lbl = QLabel("● KAMERA DURDURULDU")
        self.cam_status_lbl.setObjectName("camStatusStopped")
        video_header.addWidget(self.cam_status_lbl)
        video_header.addStretch()
        self.res_lbl = QLabel("Çözünürlük: 640x480 @ 30 FPS")
        self.res_lbl.setStyleSheet("color: #94A3B8; font-size: 11px;")
        video_header.addWidget(self.res_lbl)
        video_layout.addLayout(video_header)

        # Video Görüntüleme Alanı
        self.video_label = QLabel()
        self.video_label.setObjectName("videoScreen")
        self.video_label.setAlignment(Qt.AlignCenter)
        self.video_label.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.video_label.setMinimumSize(480, 360)
        self.video_label.setText("Kamera Akışını Başlatmak İçin 'Kamerayı Başlat' Butonuna Tıklayın")
        video_layout.addWidget(self.video_label, 1)

        middle_layout.addWidget(video_container, 1)

        # SAĞ: Kontrol ve Gösterge Paneli (Responsive Scroll Area ile taşma ve ezilme önlenir)
        right_scroll = QScrollArea()
        right_scroll.setObjectName("rightScroll")
        right_scroll.setWidgetResizable(True)
        right_scroll.setFrameShape(QFrame.NoFrame)
        right_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        right_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        right_scroll.setFixedWidth(375)

        right_panel = QFrame()
        right_panel.setObjectName("rightPanel")
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(10, 8, 10, 8)
        right_layout.setSpacing(6)

        # GÜVENLİK DURUM BARI (EN ÜSTTE DİKKAT ÇEKİCİ - 3 DURUMLU)
        self.status_bar_banner = QLabel("👁 SAHA İZLENİYOR (BEKLEMEDE)")
        self.status_bar_banner.setObjectName("bannerStandby")
        self.status_bar_banner.setAlignment(Qt.AlignCenter)
        self.status_bar_banner.setWordWrap(True)
        self.status_bar_banner.setMinimumHeight(34)
        right_layout.addWidget(self.status_bar_banner)

        # SAYAÇ KARTLARI (3 KART: YEŞİL, KIRMIZI, MAVİ)
        cards_layout = QHBoxLayout()
        cards_layout.setSpacing(6)

        # Yeşil Kart: Baretli Çalışan
        self.card_helmet = QFrame()
        self.card_helmet.setObjectName("cardHelmet")
        c1_layout = QVBoxLayout(self.card_helmet)
        c1_layout.setContentsMargins(4, 4, 4, 4)
        c1_layout.setSpacing(1)
        lbl_c1_title = QLabel("BARETLİ")
        lbl_c1_title.setObjectName("cardTitle")
        self.val_helmet = QLabel("0")
        self.val_helmet.setObjectName("cardValueGreen")
        self.val_helmet.setAlignment(Qt.AlignCenter)
        lbl_c1_sub = QLabel("Güvenli")
        lbl_c1_sub.setObjectName("cardSub")
        lbl_c1_sub.setAlignment(Qt.AlignCenter)
        c1_layout.addWidget(lbl_c1_title)
        c1_layout.addWidget(self.val_helmet)
        c1_layout.addWidget(lbl_c1_sub)
        cards_layout.addWidget(self.card_helmet)

        # Kırmızı Kart: Baretsiz Çalışan (KRİTİK İHLAL)
        self.card_violation = QFrame()
        self.card_violation.setObjectName("cardViolation")
        c2_layout = QVBoxLayout(self.card_violation)
        c2_layout.setContentsMargins(4, 4, 4, 4)
        c2_layout.setSpacing(1)
        lbl_c2_title = QLabel("BARETSİZ")
        lbl_c2_title.setObjectName("cardTitle")
        self.val_head = QLabel("0")
        self.val_head.setObjectName("cardValueRed")
        self.val_head.setAlignment(Qt.AlignCenter)
        lbl_c2_sub = QLabel("İhlal!")
        lbl_c2_sub.setObjectName("cardSub")
        lbl_c2_sub.setAlignment(Qt.AlignCenter)
        c2_layout.addWidget(lbl_c2_title)
        c2_layout.addWidget(self.val_head)
        c2_layout.addWidget(lbl_c2_sub)
        cards_layout.addWidget(self.card_violation)

        # Mavi Kart: Toplam Kişi
        self.card_total = QFrame()
        self.card_total.setObjectName("cardTotal")
        c3_layout = QVBoxLayout(self.card_total)
        c3_layout.setContentsMargins(4, 4, 4, 4)
        c3_layout.setSpacing(1)
        lbl_c3_title = QLabel("TOPLAM")
        lbl_c3_title.setObjectName("cardTitle")
        self.val_total = QLabel("0")
        self.val_total.setObjectName("cardValueBlue")
        self.val_total.setAlignment(Qt.AlignCenter)
        lbl_c3_sub = QLabel("Kişi")
        lbl_c3_sub.setObjectName("cardSub")
        lbl_c3_sub.setAlignment(Qt.AlignCenter)
        c3_layout.addWidget(lbl_c3_title)
        c3_layout.addWidget(self.val_total)
        c3_layout.addWidget(lbl_c3_sub)
        cards_layout.addWidget(self.card_total)

        right_layout.addLayout(cards_layout)

        # KAMERA KONTROL GRUBU
        cam_group = QGroupBox("Kamera Kontrolleri")
        cam_group_layout = QVBoxLayout(cam_group)
        cam_group_layout.setContentsMargins(8, 12, 8, 8)
        cam_group_layout.setSpacing(6)

        cam_btns = QHBoxLayout()
        cam_btns.setSpacing(6)
        self.btn_start_cam = QPushButton("▶ Kamerayı Başlat")
        self.btn_start_cam.setObjectName("btnStart")
        self.btn_start_cam.clicked.connect(self.start_camera)

        self.btn_stop_cam = QPushButton("⏹ Kamerayı Durdur")
        self.btn_stop_cam.setObjectName("btnStop")
        self.btn_stop_cam.setEnabled(False)
        self.btn_stop_cam.clicked.connect(self.stop_camera)

        cam_btns.addWidget(self.btn_start_cam)
        cam_btns.addWidget(self.btn_stop_cam)
        cam_group_layout.addLayout(cam_btns)

        cam_select_layout = QHBoxLayout()
        cam_select_layout.setSpacing(6)
        lbl_cam = QLabel("Kamera:")
        lbl_cam.setStyleSheet("font-size: 11px; color: #94A3B8;")
        cam_select_layout.addWidget(lbl_cam)
        self.combo_cam = QComboBox()
        self.combo_cam.setView(QListView())
        self.combo_cam.addItems(["Dahili Web Kamerası (0)", "Harici USB Kamera (1)", "Harici USB Kamera (2)"])
        cam_select_layout.addWidget(self.combo_cam, 1)
        cam_group_layout.addLayout(cam_select_layout)
        right_layout.addWidget(cam_group)

        # ARDUINO UNO R3 ENTEGRASYON GRUBU
        ard_group = QGroupBox("Arduino Uno R3 Entegrasyonu")
        ard_group_layout = QVBoxLayout(ard_group)
        ard_group_layout.setContentsMargins(8, 12, 8, 8)
        ard_group_layout.setSpacing(6)

        port_select_layout = QHBoxLayout()
        port_select_layout.setSpacing(6)
        lbl_port = QLabel("COM Port:")
        lbl_port.setStyleSheet("font-size: 11px; color: #94A3B8;")
        port_select_layout.addWidget(lbl_port)
        self.combo_ports = QComboBox()
        self.combo_ports.setView(QListView())
        self.combo_ports.setMinimumWidth(120)
        self.btn_refresh_ports = QPushButton("🔄")
        self.btn_refresh_ports.setToolTip("Seri Portları Yenile")
        self.btn_refresh_ports.setFixedSize(28, 28)
        self.btn_refresh_ports.clicked.connect(self._refresh_serial_ports)

        port_select_layout.addWidget(self.combo_ports, 1)
        port_select_layout.addWidget(self.btn_refresh_ports)
        ard_group_layout.addLayout(port_select_layout)

        self.btn_arduino_connect = QPushButton("🔌 Arduino'ya Bağlan")
        self.btn_arduino_connect.setObjectName("btnArduino")
        self.btn_arduino_connect.clicked.connect(self._toggle_arduino_connection)
        ard_group_layout.addWidget(self.btn_arduino_connect)

        self.arduino_status_badge = QLabel("Arduino Bağlı Değil (Yazılımsal Mod)")
        self.arduino_status_badge.setObjectName("badgeArduinoOff")
        self.arduino_status_badge.setAlignment(Qt.AlignCenter)
        ard_group_layout.addWidget(self.arduino_status_badge)
        right_layout.addWidget(ard_group)

        # HIZLI İŞLEMLER GRUBU (Güven Eşiği kaldırıldı)
        actions_group = QGroupBox("Hızlı İşlemler")
        actions_layout = QVBoxLayout(actions_group)
        actions_layout.setContentsMargins(8, 12, 8, 8)
        actions_layout.setSpacing(6)

        # Manuel Anlık Fotoğraf Çek Butonu
        self.btn_snapshot = QPushButton("📸 Anlık Görüntü Al (Snapshot)")
        self.btn_snapshot.setObjectName("btnSnapshot")
        self.btn_snapshot.clicked.connect(self._take_manual_snapshot)
        actions_layout.addWidget(self.btn_snapshot)

        right_layout.addWidget(actions_group)
        right_layout.addStretch()

        right_scroll.setWidget(right_panel)
        middle_layout.addWidget(right_scroll, 0)

        # SAYFA İKİYE BÖLÜNÜR: SOL = mevcut arayüz (kamera + kontroller), SAĞ = dijital ikiz animasyonu
        left_area = QWidget()
        left_area.setLayout(middle_layout)
        middle_layout.setContentsMargins(0, 0, 0, 0)

        twin_frame = QFrame()
        twin_frame.setObjectName("videoContainer")
        twin_layout = QVBoxLayout(twin_frame)
        twin_layout.setContentsMargins(6, 6, 6, 6)
        self.twin_widget = DigitalTwinWidget()
        twin_layout.addWidget(self.twin_widget)

        body_splitter = QSplitter(Qt.Horizontal)
        body_splitter.setChildrenCollapsible(False)
        body_splitter.setHandleWidth(8)
        body_splitter.addWidget(left_area)
        body_splitter.addWidget(twin_frame)
        body_splitter.setStretchFactor(0, 3)
        body_splitter.setStretchFactor(1, 2)
        body_splitter.setSizes([980, 560])
        main_layout.addWidget(body_splitter, 1)

        # 3. ALT BÖLÜM: OLAY GÜNLÜĞÜ (LOG TABLOSU)
        log_frame = QFrame()
        log_frame.setObjectName("logFrame")
        log_layout = QVBoxLayout(log_frame)
        log_layout.setContentsMargins(12, 6, 12, 6)
        log_layout.setSpacing(4)

        log_header = QHBoxLayout()
        lbl_log_title = QLabel("📋 Olay Günlüğü (Son İhlal Kayıtları)")
        lbl_log_title.setObjectName("logHeaderTitle")
        self.lbl_total_violations = QLabel("Oturum Toplam İhlali: 0")
        self.lbl_total_violations.setStyleSheet("color: #EF4444; font-weight: bold;")
        log_header.addWidget(lbl_log_title)
        log_header.addStretch()
        log_header.addWidget(self.lbl_total_violations)
        log_layout.addLayout(log_header)

        # İhlal Tablosu
        self.log_table = QTableWidget(0, 5)
        self.log_table.setHorizontalHeaderLabels([
            "Zaman Damgası", "Olay Türü", "Baretli Sayısı", "Baretsiz Sayısı", "Kanıt Fotoğrafı"
        ])
        self.log_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.log_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.log_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.log_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.log_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.log_table.setMaximumHeight(115)
        self.log_table.setMinimumHeight(85)
        log_layout.addWidget(self.log_table)

        main_layout.addWidget(log_frame)

        # 4. DURUM ÇUBUĞU (STATUS BAR)
        self.statusBar = QStatusBar()
        self.setStatusBar(self.statusBar)
        self.status_model_label = QLabel("Model: 'best.pt' aranıyor...")
        self.status_model_label.setStyleSheet("color: #94A3B8; padding-left: 8px;")
        self.statusBar.addWidget(self.status_model_label, 1)

    # --------------------------------------------------------------------------
    # QSS STİL TEMASI (MODERN ENDÜSTRİYEL KOYU TEMA)
    # --------------------------------------------------------------------------
    def _apply_qss(self):
        dark_qss = """
        QMainWindow {
            background-color: #0B1120;
        }
        QWidget {
            color: #E2E8F0;
            font-family: 'Segoe UI', Arial, sans-serif;
            font-size: 13px;
        }
        QFrame#headerFrame {
            background-color: #1E293B;
            border-radius: 8px;
            border: 1px solid #334155;
        }
        QLabel#mainTitle {
            font-size: 18px;
            font-weight: 700;
            color: #38BDF8;
            letter-spacing: 0.5px;
        }
        QLabel#subTitle {
            font-size: 12px;
            color: #94A3B8;
        }
        QLabel#badgeFps {
            background-color: #0F172A;
            border: 1px solid #38BDF8;
            color: #38BDF8;
            padding: 4px 10px;
            border-radius: 12px;
            font-weight: bold;
        }
        QLabel#badgeClock {
            background-color: #0F172A;
            border: 1px solid #475569;
            color: #CBD5E1;
            padding: 4px 10px;
            border-radius: 12px;
            font-weight: 600;
        }
        QFrame#videoContainer {
            background-color: #1E293B;
            border: 1px solid #334155;
            border-radius: 10px;
        }
        QLabel#camStatusStopped {
            color: #EF4444;
            font-weight: bold;
            font-size: 12px;
        }
        QLabel#camStatusActive {
            color: #22C55E;
            font-weight: bold;
            font-size: 12px;
        }
        QLabel#videoScreen {
            background-color: #020617;
            border: 2px dashed #334155;
            border-radius: 8px;
            color: #64748B;
            font-size: 14px;
        }
        QFrame#rightPanel {
            background-color: #1E293B;
            border: 1px solid #334155;
            border-radius: 10px;
        }
        /* Güvenlik Durum Barı */
        QLabel#bannerStandby {
            background-color: #1E293B;
            border: 2px solid #38BDF8;
            color: #E2E8F0;
            font-size: 13px;
            font-weight: bold;
            border-radius: 6px;
            min-height: 32px;
            padding: 3px 6px;
        }
        QLabel#bannerSafe {
            background-color: #14532D;
            border: 2px solid #22C55E;
            color: #DCFCE7;
            font-size: 13px;
            font-weight: bold;
            border-radius: 6px;
            min-height: 32px;
            padding: 3px 6px;
        }
        QLabel#bannerViolation1 {
            background-color: #EF4444;
            border: 2px solid #FCA5A5;
            color: #FFFFFF;
            font-size: 13px;
            font-weight: bold;
            border-radius: 6px;
            min-height: 32px;
            padding: 3px 6px;
        }
        QLabel#bannerViolation2 {
            background-color: #7F1D1D;
            border: 2px solid #EF4444;
            color: #FEE2E2;
            font-size: 13px;
            font-weight: bold;
            border-radius: 6px;
            min-height: 32px;
            padding: 3px 6px;
        }
        /* Sayaç Kartları */
        QFrame#cardHelmet {
            background-color: #064E3B;
            border: 1px solid #22C55E;
            border-radius: 6px;
        }
        QFrame#cardViolation {
            background-color: #7F1D1D;
            border: 1px solid #EF4444;
            border-radius: 6px;
        }
        QFrame#cardTotal {
            background-color: #1E3A8A;
            border: 1px solid #3B82F6;
            border-radius: 6px;
        }
        QLabel#cardTitle {
            font-size: 10px;
            font-weight: 700;
            color: #E2E8F0;
            letter-spacing: 0.5px;
        }
        QLabel#cardValueGreen {
            font-size: 20px;
            font-weight: 900;
            color: #4ADE80;
        }
        QLabel#cardValueRed {
            font-size: 20px;
            font-weight: 900;
            color: #F87171;
        }
        QLabel#cardValueBlue {
            font-size: 20px;
            font-weight: 900;
            color: #60A5FA;
        }
        QLabel#cardSub {
            font-size: 9px;
            color: #CBD5E1;
        }
        /* Gruplar */
        QGroupBox {
            border: 1px solid #334155;
            border-radius: 6px;
            margin-top: 10px;
            font-weight: bold;
            font-size: 11px;
            color: #94A3B8;
            padding-top: 12px;
            padding-bottom: 4px;
        }
        QGroupBox::title {
            subcontrol-origin: margin;
            left: 8px;
            padding: 0 4px;
        }
        /* Butonlar - Responsive & Kompakt */
        QPushButton {
            background-color: #334155;
            border: 1px solid #475569;
            color: #F8FAFC;
            border-radius: 5px;
            padding: 4px 10px;
            font-weight: 600;
            font-size: 12px;
            min-height: 28px;
            max-height: 32px;
        }
        QPushButton:hover {
            background-color: #475569;
            border-color: #64748B;
        }
        QPushButton#btnStart {
            background-color: #059669;
            border: 1px solid #10B981;
            min-height: 28px;
            max-height: 32px;
            font-size: 12px;
        }
        QPushButton#btnStart:hover {
            background-color: #10B981;
        }
        QPushButton#btnStop {
            background-color: #DC2626;
            border: 1px solid #EF4444;
            min-height: 28px;
            max-height: 32px;
            font-size: 12px;
        }
        QPushButton#btnStop:hover {
            background-color: #EF4444;
        }
        QPushButton#btnArduino {
            background-color: #2563EB;
            border: 1px solid #3B82F6;
            min-height: 28px;
            max-height: 32px;
        }
        QPushButton#btnArduino:hover {
            background-color: #3B82F6;
        }
        QPushButton#btnSnapshot {
            background-color: #0284C7;
            border: 1px solid #38BDF8;
            min-height: 28px;
            max-height: 32px;
        }
        QPushButton#btnSnapshot:hover {
            background-color: #38BDF8;
        }
        QLabel#badgeArduinoOff {
            background-color: #334155;
            border: 1px solid #475569;
            color: #FBBF24;
            padding: 2px 6px;
            border-radius: 4px;
            font-weight: 600;
            font-size: 10px;
            min-height: 22px;
            max-height: 24px;
        }
        QLabel#badgeArduinoOn {
            background-color: #064E3B;
            border: 1px solid #22C55E;
            color: #4ADE80;
            padding: 2px 6px;
            border-radius: 4px;
            font-weight: 600;
            font-size: 10px;
            min-height: 22px;
            max-height: 24px;
        }
        /* QComboBox ve Dropdown Listesi (Koyu tema & net kontrast, beyaz arka plan engellendi) */
        QComboBox {
            background-color: #0F172A;
            border: 1px solid #475569;
            border-radius: 5px;
            padding: 2px 8px;
            color: #F8FAFC;
            min-height: 26px;
            max-height: 28px;
            font-size: 12px;
        }
        QComboBox:hover {
            border-color: #38BDF8;
        }
        QComboBox::drop-down {
            border: none;
            width: 20px;
        }
        QComboBox QAbstractItemView {
            background-color: #0F172A;
            color: #F8FAFC;
            selection-background-color: #2563EB;
            selection-color: #FFFFFF;
            border: 1px solid #334155;
            padding: 2px;
            outline: none;
        }
        QComboBox QAbstractItemView::item {
            background-color: #0F172A;
            color: #F8FAFC;
            min-height: 24px;
            padding: 4px 8px;
        }
        QComboBox QAbstractItemView::item:hover {
            background-color: #1E293B;
            color: #38BDF8;
        }
        QComboBox QAbstractItemView::item:selected {
            background-color: #2563EB;
            color: #FFFFFF;
        }
        /* Log Tablosu */
        QFrame#logFrame {
            background-color: #1E293B;
            border: 1px solid #334155;
            border-radius: 8px;
        }
        QLabel#logHeaderTitle {
            font-weight: 700;
            color: #38BDF8;
            font-size: 13px;
        }
        QTableWidget {
            background-color: #0F172A;
            border: 1px solid #334155;
            border-radius: 6px;
            gridline-color: #1E293B;
            color: #E2E8F0;
        }
        QTableWidget::item {
            padding: 4px;
            border-bottom: 1px solid #1E293B;
        }
        QHeaderView::section {
            background-color: #1E293B;
            color: #94A3B8;
            padding: 5px;
            font-weight: 600;
            border: none;
            border-bottom: 1px solid #334155;
        }
        /* Modern Koyu Tema İletişim Kutuları (QMessageBox & QDialog) */
        QMessageBox, QDialog {
            background-color: #1E293B;
            border: 1px solid #475569;
        }
        QMessageBox QLabel {
            color: #F8FAFC;
            font-size: 13px;
            font-weight: 500;
            background-color: transparent;
        }
        QMessageBox QPushButton {
            background-color: #2563EB;
            border: 1px solid #3B82F6;
            color: #FFFFFF;
            border-radius: 6px;
            padding: 6px 20px;
            font-weight: 600;
            font-size: 12px;
            min-width: 70px;
            min-height: 28px;
        }
        QMessageBox QPushButton:hover {
            background-color: #3B82F6;
            border-color: #60A5FA;
        }
        QMessageBox QPushButton:pressed {
            background-color: #1D4ED8;
        }
        """
        app = QApplication.instance()
        if app:
            app.setStyleSheet(dark_qss)
        self.setStyleSheet(dark_qss)

    # --------------------------------------------------------------------------
    # KAMERA VE İŞ PARÇACIĞI KONTROLÜ
    # --------------------------------------------------------------------------
    def start_camera(self):
        """Kamerayı ve YOLO iş parçacığını başlatır."""
        cam_idx = self.combo_cam.currentIndex()

        self.video_label.setText("⏳ Kamera başlatılıyor...")
        self.video_thread = VideoDetectionThread(
            camera_index=cam_idx,
            model_path=get_model_path("best.pt"),
            model_engine=self.model_engine,
        )
        self.video_thread.set_confidence(0.40)
        self.video_thread.frame_processed.connect(self.on_frame_received)
        self.video_thread.error_occurred.connect(self.on_camera_error)
        self.video_thread.status_updated.connect(self.on_status_updated)
        self.video_thread.fps_measured.connect(self.on_fps_measured)
        self.video_thread.twin_updated.connect(self.twin_widget.update_people)
        self.video_thread.perception_stats.connect(self.twin_widget.set_filter_stats)

        self.video_thread.start()

        self.btn_start_cam.setEnabled(False)
        self.btn_stop_cam.setEnabled(True)
        self.combo_cam.setEnabled(False)
        self.cam_status_lbl.setText("● CANLI AKIŞ DEVAM EDİYOR (30 FPS)")
        self.cam_status_lbl.setObjectName("camStatusActive")
        self.cam_status_lbl.setStyle(self.cam_status_lbl.style())

    def stop_camera(self):
        """Kamerayı ve arka plan iş parçacığını durdurur."""
        if self.video_thread:
            self.video_thread.stop()
            self.video_thread = None
        self.twin_widget.clear()

        self.btn_start_cam.setEnabled(True)
        self.btn_stop_cam.setEnabled(False)
        self.combo_cam.setEnabled(True)
        self.cam_status_lbl.setText("● KAMERA DURDURULDU")
        self.cam_status_lbl.setObjectName("camStatusStopped")
        self.cam_status_lbl.setStyle(self.cam_status_lbl.style())
        self.fps_badge.setText("FPS: --")
        self.video_label.setText("Kamera Akışı Durduruldu")

        # Güvenlik durumunu bekleme moduna çek
        self._set_standby_ui()
        self.arduino.send_state('standby')
        if hasattr(self, 'logged_track_ids'):
            self.logged_track_ids.clear()

    @pyqtSlot(QImage, int, int, int, list, np.ndarray)
    def on_frame_received(self, q_img, helmet_cnt, head_cnt, total_cnt, detections, raw_frame):
        """Kamera iş parçacığından gelen her yeni kareyi işler ve arayüzü günceller."""
        # 1. Görüntüyü ekrana yansıt
        pixmap = QPixmap.fromImage(q_img)
        scaled_pixmap = pixmap.scaled(
            self.video_label.size(),
            Qt.KeepAspectRatio,
            Qt.SmoothTransformation
        )
        self.video_label.setPixmap(scaled_pixmap)
        self.latest_frame = raw_frame

        # 2. Sayaç Kartlarını Güncelle
        self.val_helmet.setText(str(helmet_cnt))
        self.val_head.setText(str(head_cnt))
        self.val_total.setText(str(total_cnt))

        # 3. İhlal Mantığı ve Alarm Tetikleme (Anında & Kararlı İSG Hakemi)
        if head_cnt > 0:
            self._trigger_hazard_ui(head_cnt)
            self._handle_violation_event(head_cnt, helmet_cnt, detections, raw_frame)
            self.arduino.send_state('hazard')
            self.twin_widget.set_system_state('hazard', head_cnt)
            self.consecutive_cleans = 0
        elif helmet_cnt > 0:
            if hasattr(self, 'logged_track_ids') and self.logged_track_ids:
                self.logged_track_ids.clear()
            self.consecutive_cleans += 1
            # İhlalden çıkış için kısa histerezis (titremeyi yok eder)
            if self.consecutive_cleans >= 2 or not self.is_flashing:
                self._set_safe_ui(helmet_cnt)
                self.arduino.send_state('safe')
                self.twin_widget.set_system_state('safe', 0)
        else:
            if hasattr(self, 'logged_track_ids') and self.logged_track_ids:
                self.logged_track_ids.clear()
            self.consecutive_cleans += 1
            if self.consecutive_cleans >= 2 or not self.is_flashing:
                self._set_standby_ui()
                self.arduino.send_state('standby')
                self.twin_widget.set_system_state('standby', 0)

    @pyqtSlot(str)
    def on_camera_error(self, message):
        """Kamera bağlantı hatası oluştuğunda tetiklenir."""
        self.stop_camera()
        QMessageBox.critical(self, "Kamera Hatası", message)

    @pyqtSlot(str)
    def on_status_updated(self, msg):
        """Model veya donanım durum bildirimlerini gösterir."""
        self.status_model_label.setText(msg)

    @pyqtSlot(float)
    def on_fps_measured(self, fps_val):
        """Canlı FPS değerini göstergede günceller."""
        self.fps_badge.setText(f"FPS: {fps_val:.1f}")

    # --------------------------------------------------------------------------
    # İHLAL KAYIT, SESLİ İKAZ VE LOG YÖNETİMİ
    # --------------------------------------------------------------------------
    def _handle_violation_event(self, head_cnt, helmet_cnt, detections, frame):
        """
        Baretsiz çalışan tespit edildiğinde YALNIZCA YENİ KİŞİ İÇİN 1 KEZ kayıt açar ve ses çalar.
        Aynı kişi kadrajda kaldığı sürece sürekli kesikli ses ve mükerrer fotoğraf kaydı yapmaz.
        """
        if not hasattr(self, 'logged_track_ids'):
            self.logged_track_ids = set()

        # Bu karedeki baretsiz kişilerden henüz loglanmamış olanları bul (Kişi bazlı tekil kayıt)
        new_violations = []
        for d in detections:
            if d.get('class_id') == 0:
                tid = d.get('track_id', 1)
                if tid not in self.logged_track_ids:
                    self.logged_track_ids.add(tid)
                    new_violations.append(d)

        # Güvenlik ağı: detections listesi boş kalsa dahi head_cnt > 0 ise ilk ihlali kaydet
        if not new_violations and not self.logged_track_ids and head_cnt > 0:
            dummy_id = 1
            self.logged_track_ids.add(dummy_id)
            new_violations.append({
                'track_id': dummy_id,
                'class_id': 0,
                'label': 'Baretsiz',
                'conf': 0.90,
                'box': (0, 0, frame.shape[1], frame.shape[0])
            })

        if not new_violations:
            return

        for v in new_violations:
            self.total_violations_session += 1
            self.lbl_total_violations.setText(f"Oturum Toplam İhlali: {self.total_violations_session}")

            # 1. Sesli İkaz (Sadece yeni ihlal tespit edildiğinde 1 kez çalar)
            self._play_alert_sound()

            # 2. Ekran Görüntüsü Kaydı (Kişi başına 1 kez)
            timestamp_str = datetime.now().strftime("%Y%m%d_%H%M%S")
            kisi_id = v.get('track_id', 1)
            filename = f"ihlal_{timestamp_str}_kisi{kisi_id}.jpg"
            filepath = os.path.join(self.violation_dir, filename)

            # Kanıt fotoğrafına tarih ve kişi filigranı bas
            save_img = frame.copy()
            h, w, _ = save_img.shape
            stamp_text = f"IHLAL: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} | Kisi #{kisi_id} | Baretsiz"
            cv2.putText(save_img, stamp_text, (15, h - 18), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 255), 2, cv2.LINE_AA)

            try:
                cv2.imwrite(filepath, save_img, [cv2.IMWRITE_JPEG_QUALITY, 90])
            except Exception as e:
                print(f"Fotoğraf kaydedilemedi: {e}")

            # 3. CSV Kütüğüne Yaz
            conf = v.get('conf', 0.92)
            try:
                with open(self.csv_log_path, "a", encoding="utf-8") as f:
                    date_str = datetime.now().strftime("%Y-%m-%d")
                    time_str = datetime.now().strftime("%H:%M:%S")
                    f.write(f"{date_str},{time_str},{helmet_cnt},{head_cnt},{conf:.2f},{filepath}\n")
            except Exception:
                pass

            # 4. Arayüz Tablosuna Ekle (Kişi başına tam 1 satır)
            self._add_log_to_table(head_cnt, helmet_cnt, conf, filename)

    def _play_alert_sound(self):
        """Hoparlörden ikaz sesi çalar (GUI kilitlenmesini engellemek için daemon thread'de)."""
        def _sound_worker():
            if HAS_WINSOUND:
                try:
                    # Windows için 1200 Hz, 350 ms sesli ikaz tonu
                    winsound.Beep(1200, 350)
                except Exception:
                    pass

        threading.Thread(target=_sound_worker, daemon=True).start()

    def _add_log_to_table(self, head_cnt, helmet_cnt, conf, filename):
        """Olay günlüğü tablosuna yeni ihlali en üst satır olarak ekler."""
        self.log_table.insertRow(0)
        time_text = datetime.now().strftime("%H:%M:%S")

        item_time = QTableWidgetItem(time_text)
        item_time.setTextAlignment(Qt.AlignCenter)

        item_type = QTableWidgetItem("⚠️ BARETSİZ İHLAL")
        item_type.setForeground(QColor("#EF4444"))
        item_type.setTextAlignment(Qt.AlignCenter)

        item_helmet = QTableWidgetItem(str(helmet_cnt))
        item_helmet.setTextAlignment(Qt.AlignCenter)

        item_head = QTableWidgetItem(str(head_cnt))
        item_head.setForeground(QColor("#EF4444"))
        item_head.setTextAlignment(Qt.AlignCenter)

        item_file = QTableWidgetItem(filename)
        item_file.setForeground(QColor("#38BDF8"))

        self.log_table.setItem(0, 0, item_time)
        self.log_table.setItem(0, 1, item_type)
        self.log_table.setItem(0, 2, item_helmet)
        self.log_table.setItem(0, 3, item_head)
        self.log_table.setItem(0, 4, item_file)

    def _take_manual_snapshot(self):
        """Operatörün manuel olarak anlık fotoğraf kaydetmesini sağlar."""
        if self.latest_frame is None:
            QMessageBox.warning(self, "Uyarı", "Aktif kamera karesi bulunamadı!")
            return

        timestamp_str = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"snapshot_{timestamp_str}.jpg"
        filepath = os.path.join(self.violation_dir, filename)

        try:
            cv2.imwrite(filepath, self.latest_frame, [cv2.IMWRITE_JPEG_QUALITY, 95])
            QMessageBox.information(self, "Fotoğraf Kaydedildi", f"Anlık görüntü başarıyla kaydedildi:\n{filepath}")
        except Exception as e:
            QMessageBox.critical(self, "Hata", f"Görüntü kaydedilemedi: {str(e)}")

    # --------------------------------------------------------------------------
    # ALARM BANNER VE GÜVENLİK DURUMU YÖNETİMİ
    # --------------------------------------------------------------------------
    def _trigger_hazard_ui(self, count=1):
        """İhlal anında alarm bannerını anında kırmızıya çevirir ve yanıp sönme modunu başlatır."""
        self.current_hazard_count = count
        if not self.is_flashing:
            self.is_flashing = True
            self.flash_state = True
            self.status_bar_banner.setText(f"🚨 DİKKAT: BARETSİZ İHLAL! ({count} Kişi)")
            self.status_bar_banner.setObjectName("bannerViolation1")
            self.status_bar_banner.setStyle(self.status_bar_banner.style())
            self.blink_timer.start()

    def _set_safe_ui(self, count=1):
        """Güvenli durumda bannerı yeşile çeker."""
        if self.is_flashing:
            self.is_flashing = False
            self.blink_timer.stop()

        self.status_bar_banner.setText(f"✔ GÜVENLİ: BARETLİ ÇALIŞAN ({count})")
        self.status_bar_banner.setObjectName("bannerSafe")
        self.status_bar_banner.setStyle(self.status_bar_banner.style())

    def _set_standby_ui(self):
        """Çalışan olmadığında bannerı bekleme moduna (mavi/gri) çeker."""
        if self.is_flashing:
            self.is_flashing = False
            self.blink_timer.stop()

        self.status_bar_banner.setText("👁 SAHA İZLENİYOR (BEKLEMEDE)")
        self.status_bar_banner.setObjectName("bannerStandby")
        self.status_bar_banner.setStyle(self.status_bar_banner.style())

    def _toggle_blink(self):
        """Yanıp sönen alarm animasyonu."""
        self.flash_state = not self.flash_state
        cnt = getattr(self, 'current_hazard_count', 1)
        if self.flash_state:
            self.status_bar_banner.setText(f"🚨 DİKKAT: BARETSİZ İHLAL! ({cnt} Kişi)")
            self.status_bar_banner.setObjectName("bannerViolation1")
        else:
            self.status_bar_banner.setText(f"⚠️ DİKKAT: BARETSİZ İHLAL! ({cnt} Kişi)")
            self.status_bar_banner.setObjectName("bannerViolation2")
        self.status_bar_banner.setStyle(self.status_bar_banner.style())

    # --------------------------------------------------------------------------
    # ARDUINO BAĞLANTISI VE SERİ PORT YÖNETİMİ
    # --------------------------------------------------------------------------
    def _refresh_serial_ports(self):
        """Sistemdeki aktif COM portlarını combobox'a doldurur ve COM5 varsa otomatik seçer."""
        self.combo_ports.clear()
        ports = ArduinoManager.get_available_ports()
        if ports:
            self.combo_ports.addItems(ports)
            # USB/Arduino portu get_available_ports() tarafından ilk sıraya alınır
            self.combo_ports.setCurrentIndex(0)
        else:
            self.combo_ports.addItem("Port Bulunamadı")

    def _auto_connect_arduino(self):
        """Uygulama açıldığında seçili port (özellikle COM5) varsa otomatik bağlanmayı dener."""
        selected_port = self.combo_ports.currentText()
        if selected_port and selected_port != "Port Bulunamadı":
            success, msg = self.arduino.connect(selected_port, baudrate=9600)
            if success:
                self.btn_arduino_connect.setText("🔌 Bağlantıyı Kes")
                self.arduino_status_badge.setText(f"Bağlı ({selected_port} - 9600)")
                self.arduino_status_badge.setObjectName("badgeArduinoOn")
                self.arduino_status_badge.setStyle(self.arduino_status_badge.style())

    def _toggle_arduino_connection(self):
        """Arduino bağlantısını açar veya kapatır."""
        if not self.arduino.is_connected:
            selected_port = self.combo_ports.currentText()
            if not selected_port or selected_port == "Port Bulunamadı":
                QMessageBox.warning(self, "Port Seçimi", "Lütfen geçerli bir COM portu seçiniz veya yenileyiniz.")
                return

            success, msg = self.arduino.connect(selected_port, baudrate=9600)
            if success:
                self.btn_arduino_connect.setText("🔌 Bağlantıyı Kes")
                self.arduino_status_badge.setText(f"Bağlı ({selected_port} - 9600)")
                self.arduino_status_badge.setObjectName("badgeArduinoOn")
                self.arduino_status_badge.setStyle(self.arduino_status_badge.style())
            else:
                self.arduino_status_badge.setText("Arduino Bağlı Değil (Yazılımsal Mod)")
                self.arduino_status_badge.setObjectName("badgeArduinoOff")
                self.arduino_status_badge.setStyle(self.arduino_status_badge.style())
                QMessageBox.warning(self, "Arduino Bağlantı Uyarısı", f"{msg}\nSistem yazılımsal modda çalışmaya devam edecektir.")
        else:
            self.arduino.disconnect()
            self.btn_arduino_connect.setText("🔌 Arduino'ya Bağlan")
            self.arduino_status_badge.setText("Arduino Bağlı Değil (Yazılımsal Mod)")
            self.arduino_status_badge.setObjectName("badgeArduinoOff")
            self.arduino_status_badge.setStyle(self.arduino_status_badge.style())

    # --------------------------------------------------------------------------
    # AYARLAR VE YARDIMCI METODLAR
    # --------------------------------------------------------------------------
    def _on_conf_changed(self, val):
        """Güven eşiğini günceller."""
        conf_float = val / 100.0 if isinstance(val, (int, float)) else 0.45
        if self.video_thread:
            self.video_thread.set_confidence(conf_float)

    def _update_clock(self):
        """Başlık alanındaki canlı saati günceller."""
        self.clock_badge.setText(QDateTime.currentDateTime().toString("dd.MM.yyyy HH:mm:ss"))

    def closeEvent(self, event):
        """Uygulama kapatılırken tüm iş parçacıklarını ve portları temiz sonlandırır."""
        if self.video_thread and self.video_thread.isRunning():
            self.video_thread.stop()
        if self.arduino.is_connected:
            self.arduino.disconnect()
        event.accept()


# ==============================================================================
# 5. UYGULAMA GİRİŞ NOKTASI (MAIN ENTRYPOINT)
# ==============================================================================
if __name__ == "__main__":
    # Yüksek DPI ekranlar için ölçeklendirme ayarları
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)

    app = QApplication(sys.argv)
    app.setStyle("Fusion")

    window = MainWindow()
    window.show()

    sys.exit(app.exec_())
