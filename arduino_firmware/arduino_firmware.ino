/*
 * ==============================================================================
 * Proje: İş Sağlığı ve Güvenliği (İSG) Baret Denetim Sistemi - Arduino Uno R3
 * Açıklama: Python PyQt5 arayüzünden gelen 3 durumlu İSG komutlarını dinler:
 *           '1' (İhlal)   : Kırmızı LED AÇIK + Kesikli Buzzer Siren
 *           '0' (Güvenli) : Yeşil LED AÇIK (SADECE Baretli Varken)
 *           'C' (Bekleme) : TEPKİSİZ NÖTR MOD (Saha Boş -> Tüm LED'ler ve Buzzer KAPALI)
 * ==============================================================================
 * GÜVENLİK KORUMASI (OTOMATİK ZAMAN AŞIMI):
 * Uygulama kapandığında veya 1.2 saniye yeni komut gelmediğinde
 * Arduino TÜM IŞIKLARI (Yeşil LED dahil) VE BUZZER'I OTOMATİK SÖNDÜRÜR.
 * Hiçbir ışık açık takılı kalmaz!
 * ==============================================================================
 * PINLER (Son Fotoğraftaki Devreye Birebir Göre):
 * - Kırmızı LED + Buzzer      : Pin 7  (Beyaz kablo) -> Ortak hat
 * - Mavi LED (Güvenli)        : Pin 12 (Mor kablo)   -> Direnç -> Mavi LED (+)
 * - Ortak Toprak (GND)        : Pin 13 (Kahverengi kablo - Sanal GND) -> Breadboard (-) rayı
 * ==============================================================================
 */

const int PIN_ALARM       = 7;   // Beyaz Kablo (Kırmızı LED + Buzzer ortak pini)
const int PIN_LED_SAFE    = 12;  // Mor Kablo (Mavi Güvenli LED'i)
const int PIN_GND_VIRTUAL = 13;  // Kahverengi Kablo (Sanal GND - daima LOW)

char currentCommand = 'C'; // Varsayılan: Boş Saha / Bekleme (Tüm ikazlar kapalı)
unsigned long lastBuzzerToggle = 0;
bool alarmState = false;

// Zaman aşımı koruması (Uygulama kapanınca ışıkları kapatır)
unsigned long lastCommandTime = 0;
const unsigned long COMMAND_TIMEOUT = 1200; // 1.2 saniye

void alarmOff() {
  noTone(PIN_ALARM);
  digitalWrite(PIN_ALARM, LOW);
}

void allOutputsOff() {
  digitalWrite(PIN_LED_SAFE, LOW);
  alarmOff();
  alarmState = false;
}

void setup() {
  Serial.begin(9600);

  pinMode(PIN_ALARM, OUTPUT);
  pinMode(PIN_LED_SAFE, OUTPUT);
  pinMode(PIN_GND_VIRTUAL, OUTPUT);
  digitalWrite(PIN_GND_VIRTUAL, LOW); // Pin 13 sabit GND (0V)

  allOutputsOff();

  // Açılışta kısa donanım kontrolü (Kırmızı LED+Buzzer ve Mavi LED testi)
  digitalWrite(PIN_ALARM, HIGH);
  tone(PIN_ALARM, 2200);
  delay(80);
  alarmOff();
  delay(60);

  digitalWrite(PIN_LED_SAFE, HIGH);
  delay(120);
  digitalWrite(PIN_LED_SAFE, LOW);

  // Sistem açıldı: Boş sahada tüm ışıklar kapalı bekler
  allOutputsOff();
  lastCommandTime = millis();
}

void loop() {
  if (Serial.available() > 0) {
    char cmd = Serial.read();
    if (cmd == '1' || cmd == '0' || cmd == 'H' || cmd == 'S' || cmd == 'C') {
      currentCommand = cmd;
      lastCommandTime = millis();
    }
  }

  // ============================================================================
  // FAIL-SAFE GÜVENLİK KORUMASI (ZAMAN AŞIMI VE UYGULAMA KAPANIŞI):
  // Bilgisayardan 1.2 saniye komut gelmezse veya uygulama kapatılırsa
  // otomatik olarak TÜM IŞIKLARI VE BUZZER'I SÖNDÜR!
  // ============================================================================
  if (currentCommand != 'C' && (millis() - lastCommandTime > COMMAND_TIMEOUT)) {
    currentCommand = 'C';
    allOutputsOff();
  }

  // ============================================================================
  // 1. DURUM: İHLAL ('1' veya 'H') -> BARETSİZ KİŞİ TESPİT EDİLDİ!
  // ============================================================================
  if (currentCommand == '1' || currentCommand == 'H') {
    digitalWrite(PIN_LED_SAFE, LOW);

    unsigned long currentMillis = millis();
    if (currentMillis - lastBuzzerToggle >= 140) {
      lastBuzzerToggle = currentMillis;
      alarmState = !alarmState;
      if (alarmState) {
        digitalWrite(PIN_ALARM, HIGH);
        tone(PIN_ALARM, 2400);
      } else {
        alarmOff();
      }
    }
  }
  // ============================================================================
  // 2. DURUM: GÜVENLİ ('0' veya 'S') -> SADECE BARETLİ KİŞİ VAR!
  // ============================================================================
  else if (currentCommand == '0' || currentCommand == 'S') {
    alarmOff();
    digitalWrite(PIN_LED_SAFE, HIGH);  // SADECE baretli varken MAVİ LED YANAR!
    alarmState = false;
  }
  // ============================================================================
  // 3. DURUM: BEKLEME ('C') -> SAHA BOŞ / UYGULAMA KAPALI / TEPKİSİZ MOD
  // ============================================================================
  else {
    allOutputsOff(); // Mavi LED, Kırmızı LED ve Buzzer kapanır!
  }
}