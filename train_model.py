# -*- coding: utf-8 -*-
"""
İSG Baret Denetim Sistemi - Model İyileştirme ve Fine-Tuning Scripti
Bu script; başörtüsü, türban, bere ve şapka gibi baret sanılan negatif örnekleri
'head' (baretsiz / sınıf 0) olarak etiketleyip modeli yeniden eğitir.

Kullanım:
1. Google Colab veya GPU'lu bilgisayarda:
   python train_model.py
2. Çıkan 'runs/detect/train/weights/best.pt' dosyasını proje ana dizinindeki
   'best.pt' ile değiştirin.
"""

import os
import shutil
import glob
from ultralytics import YOLO

# 1. TEMEL PARAMETRELER
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_YAML = os.path.join(BASE_DIR, "data.yaml")
EPOCHS = 50
IMG_SIZE = 640
BATCH_SIZE = 16

def prepare_training():
    print("=" * 60)
    print("🦺 İSG Baret Denetim Modeli Fine-Tuning Başlatılıyor...")
    print("=" * 60)
    
    # Mevcut ağırlıklar üzerinden devam et (Transfer Learning / Fine-Tuning)
    base_model_path = os.path.join(BASE_DIR, "best.pt")
    if os.path.exists(base_model_path):
        print(f"📦 Mevcut model bulundu: {base_model_path} (Ağırlıklar transfer edilecek)")
        model = YOLO(base_model_path)
    else:
        print("ℹ️ Temel YOLOv8n modeli indiriliyor...")
        model = YOLO("yolov8n.pt")
        
    return model

def run_train():
    model = prepare_training()
    
    # Colab veya yerel veri yolu kontrolü
    yaml_path = DATA_YAML
    if not os.path.exists(yaml_path):
        colab_merged = "/content/birlesik_veri/data.yaml"
        if os.path.exists(colab_merged):
            yaml_path = colab_merged
        else:
            print(f"⚠️ data.yaml bulunamadı! Colab v2 notebook üzerinden veri setini birleştirip eğitin.")
            print("Yapay_zeka_destekli_baret_tanıma_sistemi_v2.ipynb dosyasını Colab'da çalıştırabilirsiniz.")
            return

    print(f"🚀 Eğitim Başlatılıyor: Veri Seti -> {yaml_path}")
    results = model.train(
        data=yaml_path,
        epochs=EPOCHS,
        imgsz=IMG_SIZE,
        batch=BATCH_SIZE,
        patience=15,             # Erken durdurma (Overfitting koruması)
        optimizer="AdamW",
        lr0=0.001,
        lrf=0.01,
        hsv_h=0.015,             # Renk artırma (Baret sarı/beyaz/mavi renk tonlarını pekiştirir)
        hsv_s=0.7,
        hsv_v=0.4,
        degrees=10.0,
        translate=0.1,
        scale=0.5,
        shear=2.0,
        mosaic=1.0,
        flipud=0.0,
        fliplr=0.5,
        save=True,
        plots=True
    )
    
    print("\n✅ Eğitim tamamlandı! En iyi ağırlıklar (best.pt) kaydedildi.")
    
if __name__ == "__main__":
    run_train()
