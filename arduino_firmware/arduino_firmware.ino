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
 * PINLER:
 * - Kırmızı LED : Pin 13 (Uzun) + GND (Kısa)
 * - Yeşil LED   : Pin 12 (Uzun) + Pin 11 (Kısa - Sanal GND)
 * - Buzzer      : Pin 8 (Beyaz) + Arduino GND (Siyah)
 * ==============================================================================
 */

const int PIN_BUZZER_8    = 8;   // Beyaz Kablo (Buzzer +)
const int PIN_LED_RED     = 13;  // Kırmızı İhlal LED'i
const int PIN_LED_GREEN   = 12;  // Yeşil Güvenli LED'i
const int PIN_GND_GREEN   = 11;  // Yeşil LED için Sanal GND

char currentCommand = 'C'; // Varsayılan: Boş Saha / Bekleme (Tüm ikazlar kapalı)
unsigned long lastBuzzerToggle = 0;
bool buzzerState = false;

// Zaman aşımı koruması (Uygulama kapanınca ışıkları kapatır)
unsigned long lastCommandTime = 0;
const unsigned long COMMAND_TIMEOUT = 1200; // 1.2 saniye

void buzzerQuiet() {
  noTone(PIN_BUZZER_8);
  digitalWrite(PIN_BUZZER_8, LOW);
}

void allOutputsOff() {
  digitalWrite(PIN_LED_RED, LOW);
  digitalWrite(PIN_LED_GREEN, LOW);
  buzzerQuiet();
  buzzerState = false;
}

void setup() {
  Serial.begin(9600);
  
  pinMode(PIN_BUZZER_8, OUTPUT);
  pinMode(PIN_LED_RED, OUTPUT);
  pinMode(PIN_LED_GREEN, OUTPUT);
  pinMode(PIN_GND_GREEN, OUTPUT);
  
  digitalWrite(PIN_GND_GREEN, LOW); // Pin 11 daimi 0V (GND)
  allOutputsOff();
  
  // Açılışta kısa donanım kontrolü (göz kırpma)
  digitalWrite(PIN_LED_RED, HIGH);
  digitalWrite(PIN_BUZZER_8, HIGH);
  tone(PIN_BUZZER_8, 2200);
  delay(80);
  buzzerQuiet();
  digitalWrite(PIN_LED_RED, LOW);
  delay(60);
  
  digitalWrite(PIN_LED_GREEN, HIGH);
  digitalWrite(PIN_BUZZER_8, HIGH);
  tone(PIN_BUZZER_8, 2400);
  delay(80);
  buzzerQuiet();
  digitalWrite(PIN_LED_GREEN, LOW);
  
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
    digitalWrite(PIN_LED_GREEN, LOW);
    digitalWrite(PIN_LED_RED, HIGH);

    unsigned long currentMillis = millis();
    if (currentMillis - lastBuzzerToggle >= 120) {
      lastBuzzerToggle = currentMillis;
      buzzerState = !buzzerState;
      if (buzzerState) {
        digitalWrite(PIN_BUZZER_8, HIGH);
        tone(PIN_BUZZER_8, 2400);
      } else {
        buzzerQuiet();
      }
    }
  } 
  // ============================================================================
  // 2. DURUM: GÜVENLİ ('0' veya 'S') -> SADECE BARETLİ KİŞİ VAR!
  // ============================================================================
  else if (currentCommand == '0' || currentCommand == 'S') {
    digitalWrite(PIN_LED_RED, LOW);
    buzzerQuiet();
    digitalWrite(PIN_LED_GREEN, HIGH);  // SADECE baretli varken YEŞİL YANAR!
    buzzerState = false;
  }
  // ============================================================================
  // 3. DURUM: BEKLEME ('C') -> SAHA BOŞ / UYGULAMA KAPALI / TEPKİSİZ MOD
  // ============================================================================
  else {
    allOutputsOff(); // Yeşil ve Kırmızı LED söner, Buzzer susar!
  }
}