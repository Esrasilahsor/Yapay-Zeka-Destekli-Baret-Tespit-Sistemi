/*
 * ==============================================================================
 * İSG Baret Denetim Sistemi - Arduino Uno R3
 * '1' / 'H' : İhlal   -> Kırmızı LED + kesikli Buzzer (Pin 7)
 * '0' / 'S' : Güvenli -> Mavi LED (Pin 12)
 * 'C'       : Bekleme -> Hepsi KAPALI
 * 'P'       : Ping    -> "ARDUINO_ISG" cevabı (Python otomatik port bulma)
 * 1.2 sn komut gelmezse her şey otomatik kapanır (fail-safe).
 * ------------------------------------------------------------------------------
 * PINLER:
 * - Kırmızı LED + Buzzer : Pin 7  (Beyaz kablo)
 * - Mavi LED (Güvenli)   : Pin 12 (Mor kablo)  -> Direnç -> Mavi LED (+)
 * - Ortak GND            : Pin 13 (Kahverengi kablo - Sanal GND, daima LOW)
 * ==============================================================================
 */

const int PIN_ALARM       = 7;
const int PIN_LED_SAFE    = 12;
const int PIN_GND_VIRTUAL = 13;

char currentCommand = 'C';
unsigned long lastBuzzerToggle = 0;
bool alarmState = false;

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
  digitalWrite(PIN_GND_VIRTUAL, LOW);

  allOutputsOff();

  // Açılışta kısa donanım testi
  digitalWrite(PIN_ALARM, HIGH);
  tone(PIN_ALARM, 2200);
  delay(80);
  alarmOff();
  delay(60);

  digitalWrite(PIN_LED_SAFE, HIGH);
  delay(120);
  digitalWrite(PIN_LED_SAFE, LOW);

  allOutputsOff();
  lastCommandTime = millis();
}

void loop() {
  while (Serial.available() > 0) {
    char cmd = Serial.read();

    if (cmd == 'P') {
      Serial.println("ARDUINO_ISG");   // Port tespiti için cevap
    }
    else if (cmd == '1' || cmd == '0' || cmd == 'H' || cmd == 'S' || cmd == 'C') {
      currentCommand = cmd;
      lastCommandTime = millis();
    }
  }

  // FAIL-SAFE: 1.2 sn komut yoksa her şeyi kapat
  if (currentCommand != 'C' && (millis() - lastCommandTime > COMMAND_TIMEOUT)) {
    currentCommand = 'C';
    allOutputsOff();
  }

  // 1. İHLAL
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
  // 2. GÜVENLİ
  else if (currentCommand == '0' || currentCommand == 'S') {
    alarmOff();
    digitalWrite(PIN_LED_SAFE, HIGH);
    alarmState = false;
  }
  // 3. BEKLEME
  else {
    allOutputsOff();
  }
}
