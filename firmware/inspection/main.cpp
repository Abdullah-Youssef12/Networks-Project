#include <WiFi.h>
#include <Preferences.h>
#include <lwip/sockets.h>
#include <driver/rtc_io.h>
#include <esp_sleep.h>
#include <cerrno>
#include "../station.h"
#include "secrets.h"
#include "benchmark.h"
#include "secure.h"
#include "ota.h"

// Declared here: including esp_crt_bundle.h by name selects the Arduino copy instead.
extern "C" esp_err_t esp_crt_bundle_attach(void *conf);
// Keep a freshly updated image unconfirmed until it has reached the gateway.
extern "C" bool verifyRollbackLater() { return true; }

#ifndef FW_VERSION
#define FW_VERSION "bonus-1.0"
#endif

namespace {
// The gateway reads this marker from an uploaded image to learn its version.
const char FIRMWARE_TAG[] = "MCT431FW:" FW_VERSION;

constexpr uint8_t BOOT_BUTTON = 0;
constexpr uint32_t SENSOR_CHECK_S = 15, IDLE_CHECK_S = 15;
constexpr uint32_t RELAY_DEADLINE_MS = 8000, UNCONFIRMED_LIMIT_MS = 90000;
constexpr size_t MAX_FRAME = 4200;

enum class Path : uint8_t { Direct, Relay };
enum class Nap : uint8_t { None, Sensor, Network, Inactivity };

// Survives deep sleep, not a reset.
RTC_DATA_ATTR bool sensorFailed = false;
RTC_DATA_ATTR uint32_t sleepCount = 0;
RTC_DATA_ATTR uint8_t networkFailures = 0;
RTC_DATA_ATTR Nap lastNap = Nap::None;

Preferences settings;
Path path = Path::Direct;
String relayUrl;
WiFiClient tcp;
esp_mqtt_client_handle_t relay = nullptr;
volatile bool relayUp = false;
QueueHandle_t relayInbox = nullptr;
struct Packet {
  size_t length;
  uint8_t data[1];
};

bool linkActive = false, servicesRunning = false, writeFailed = false;
bool statusSent = false, quietCheck = false, pendingImage = false;
uint32_t lastDialAt = 0, reconnectMs = 1000, lostAt = 0, joinAt = 0, announcedAt = 0, activityAt = 0;
uint32_t frameBegan = 0, frameLength = 0;
size_t prefixRead = 0, bodyRead = 0;
uint8_t inbound[MAX_FRAME];
uint8_t plain[MAX_FRAME];

CommandLedger commands;
Id batch;
bool batchKnown = false, configured = false;
uint32_t inspectionMs = 0;
int32_t k = 0, n = 0;

enum class Verdict : uint8_t { Empty, Pending, Pass, Fail };
struct Job {
  Id id;
  Verdict verdict = Verdict::Empty;
};
Job jobs[MAX_PARTS];
uint16_t activePart = 0;
uint32_t startedAt = 0;

void resetBatch() {
  commands.clear();
  batchKnown = configured = false;
  activePart = 0;
  statusSent = false;
  ota::abort();
  for (auto &job : jobs) job.verdict = Verdict::Empty;
}

bool sendFrame(const uint8_t *sealed, size_t length) {
  if (path == Path::Relay) {
    return relayUp && esp_mqtt_client_publish(relay, "mct431/relay/up",
        reinterpret_cast<const char *>(sealed), length, 0, 0) >= 0;
  }
  if (!linkActive || writeFailed) return false;
  uint8_t frame[MAX_BODY + secure::OVERHEAD + 4];
  for (size_t i = 0; i < 4; ++i) frame[i] = length >> (8 * (3 - i));
  memcpy(frame + 4, sealed, length);
  size_t sent = 0;
  const uint32_t began = millis();
  while (sent < length + 4 && !elapsed(millis(), began, 150)) {
    const int written = ::send(tcp.fd(), frame + sent, length + 4 - sent, MSG_DONTWAIT);
    if (written > 0) sent += written;
    else if (written < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) delay(1);
    else break;
  }
  writeFailed = sent != length + 4;
  return !writeFailed;
}

bool sendMessage(JsonDocument &message);
void expireLink();
extern Station station;

Station station("B", sendMessage, resetBatch, expireLink);

bool sendMessage(JsonDocument &message) {
  char text[MAX_BODY + 1];
  const size_t length = measureJson(message);
  if (!length || length > MAX_BODY) return false;
  serializeJson(message, text, sizeof(text));
  uint8_t sealed[MAX_BODY + secure::OVERHEAD];
  const size_t size = secure::seal(reinterpret_cast<uint8_t *>(text), length, station.bootId().bytes, sealed);
  return size && sendFrame(sealed, size);
}

void expireLink() {
  if (path == Path::Direct) writeFailed = true;
}

bool usedJobId(const Id &id) {
  for (const auto &job : jobs) {
    if (job.verdict != Verdict::Empty && job.id == id) return true;
  }
  return false;
}

void handleControl(JsonObjectConst message, Operation operation) {
  Request request;
  if (!identify(message, operation, request)) return;
  const bool valid = operation == Operation::Config ? readConfig(message, 'B', request)
                                                    : message.size() == 6;
  station.ack(request, "delivered");
  if (!valid) {
    station.ack(request, "rejected", "BAD_CONFIG");
    return;
  }
  if (station.replay(commands, request)) return;
  if (usedJobId(request.id)) {
    station.ack(request, "rejected", "ID_CONFLICT");
    return;
  }
  Command *entry = commands.add(request);
  if (!entry) {
    station.ack(request, "rejected", "DEVICE_ERROR");
    return;
  }
  if (operation == Operation::Config && batchKnown) {
    entry->rejection = "BAD_STATE";
  } else if (operation == Operation::Stop && batchKnown && !(batch == request.batch)) {
    entry->rejection = "STALE_BATCH";
  }
  if (entry->rejection) {
    station.ack(request, "rejected", entry->rejection);
    return;
  }

  station.ack(request, "accepted");
  batch = request.batch;
  batchKnown = true;
  configured = operation == Operation::Config;
  if (configured) {
    inspectionMs = request.duration;
    k = request.k;
    n = request.n;
  } else {
    // The gateway has already fenced this batch. Nothing pending may resume.
    activePart = 0;
  }
  station.finish(*entry);
}

const char *verdictText(Verdict verdict) { return verdict == Verdict::Fail ? "FAIL" : "PASS"; }

void handleInspect(JsonObjectConst message) {
  Request request;
  if (!identify(message, Operation::Inspect, request) || message.size() != 7 ||
      !number(message["part_id"], 1, MAX_PARTS)) return;
  request.part = message["part_id"].as<uint16_t>();
  station.ack(request, "delivered");
  if (!batchKnown || !(batch == request.batch)) {
    station.ack(request, "rejected", "STALE_BATCH");
    return;
  }
  Job &job = jobs[request.part - 1];
  if (job.verdict != Verdict::Empty) {
    if (!(job.id == request.id)) {
      station.ack(request, "rejected", "ID_CONFLICT");
    } else {
      station.ack(request, "accepted");
      if (job.verdict == Verdict::Pending && !configured) station.complete(request, "CANCELLED");
      if (job.verdict == Verdict::Pass || job.verdict == Verdict::Fail)
        station.complete(request, nullptr, verdictText(job.verdict));
    }
    return;
  }
  if (!configured || activePart) {
    station.ack(request, "rejected", "BAD_STATE");
    return;
  }
  if (commands.find(request.id) || usedJobId(request.id)) {
    station.ack(request, "rejected", "ID_CONFLICT");
    return;
  }
  job.id = request.id;
  job.verdict = Verdict::Pending;
  activePart = request.part;
  startedAt = millis();
  station.ack(request, "accepted");
}

void pollInspection(uint32_t now) {
  if (!activePart || !elapsed(now, startedAt, inspectionMs)) return;
  Job &job = jobs[activePart - 1];
  job.verdict = (static_cast<int64_t>(activePart) + k) % n == 0 ? Verdict::Fail : Verdict::Pass;
  Request request;
  request.operation = Operation::Inspect;
  request.id = job.id;
  request.batch = batch;
  request.part = activePart;
  activePart = 0;
  station.complete(request, nullptr, verdictText(job.verdict));
}

void sendStatus() {
  JsonDocument message;
  station.envelope(message, "status");
  const esp_sleep_wakeup_cause_t cause = esp_sleep_get_wakeup_cause();
  message["fw"] = FIRMWARE_TAG + 9;
  message["path"] = path == Path::Relay ? "relay" : "direct";
  message["ip"] = WiFi.localIP().toString();
  message["rssi"] = min<int>(0, WiFi.RSSI());
  message["wake"] = cause == ESP_SLEEP_WAKEUP_TIMER ? "timer" : cause == ESP_SLEEP_WAKEUP_EXT0 ? "button"
      : esp_reset_reason() == ESP_RST_SW ? "restart" : "boot";
  message["sensor_ok"] = !sensorFailed;
  message["sleeps"] = sleepCount;
  sendMessage(message);
}

void stopRelay() {
  if (relay) {
    esp_mqtt_client_destroy(relay);
    relay = nullptr;
  }
  relayUp = false;
  Packet *packet;
  while (xQueueReceive(relayInbox, &packet, 0) == pdTRUE) free(packet);
}

void deepSleep(Nap reason, uint32_t seconds) {
  // Sleeping would reboot an unconfirmed image, which the bootloader treats as a failure.
  if (pendingImage || ota::active) return;
  if (station.isLive()) {
    JsonDocument message;
    station.envelope(message, "sleep");
    message["reason"] = reason == Nap::Sensor ? "sensor" : "inactivity";
    message["wake_s"] = seconds;
    sendMessage(message);
    delay(250);
  }
  Serial.printf("Deep sleep: %s, wake in %u s or on BOOT\n",
                reason == Nap::Sensor ? "sensor failure" : reason == Nap::Network ? "network drop" : "inactivity",
                seconds);
  Serial.flush();
  lastNap = reason;
  ++sleepCount;
  tcp.stop();
  stopRelay();
  benchmark::stop();
  WiFi.disconnect(true);
  WiFi.mode(WIFI_OFF);
  while (digitalRead(BOOT_BUTTON) == LOW) delay(10);
  delay(50);
  rtc_gpio_pullup_en(GPIO_NUM_0);
  esp_sleep_enable_ext0_wakeup(GPIO_NUM_0, 0);
  esp_sleep_enable_timer_wakeup(1000000ULL * seconds);
  esp_deep_sleep_start();
}

void joinNetwork() {
  joinAt = millis();
  if (path == Path::Relay) WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  else WiFi.begin(HOME_SSID, HOME_PASSWORD);
}

void dropLink(uint32_t now) {
  tcp.stop();
  if (station.isBound()) station.invalidate();
  prefixRead = bodyRead = frameLength = 0;
  linkActive = writeFailed = false;
  lastDialAt = now;
  Serial.println("Gateway link closed");
}

// Leave the current network and try the other one (operator request or fallback).
void switchPath(Path next) {
  dropLink(millis());
  stopRelay();
  if (servicesRunning) benchmark::stop();
  servicesRunning = false;
  WiFi.disconnect();
  path = next;
  station.deadline = path == Path::Relay ? RELAY_DEADLINE_MS : DEADLINE_MS;
  lostAt = millis();
  reconnectMs = 1000;
  joinNetwork();
  Serial.println(path == Path::Relay ? "Path: relay through the second network" : "Path: direct LAN");
}

void reply(const char *state, const char *error = "") {
  JsonDocument message;
  station.envelope(message, "ota");
  message["state"] = state;
  message["offset"] = static_cast<uint32_t>(ota::written);
  message["error"] = error;
  sendMessage(message);
}

void handleManagement(JsonObjectConst message, const char *type) {
  if (same(type, "power")) {
    if (!number(message["idle_s"], 0, 3600) || !message["hold"].is<bool>()) return;
    const bool hold = message["hold"];
    const char *sensor = message["sensor"].as<const char *>();
    if (same(sensor, "clear") && sensorFailed) {
      sensorFailed = false;
      sendStatus();
    } else if (same(sensor, "fail") && !sensorFailed) {
      sensorFailed = true;
      sendStatus();
    }
    if (hold) {
      activityAt = millis();
      quietCheck = false;
    }
    const uint32_t idle = message["idle_s"].as<uint32_t>();
    if (!idle) quietCheck = false;
    if (sensorFailed) deepSleep(Nap::Sensor, SENSOR_CHECK_S);
    else if (!hold && idle && !activePart && (quietCheck || elapsed(millis(), activityAt, idle * 1000)))
      deepSleep(Nap::Inactivity, IDLE_CHECK_S);
  } else if (same(type, "net")) {
    const char *url = message["url"].as<const char *>();
    const char *wanted = message["path"].as<const char *>();
    if (url && strncmp(url, "wss://", 6) == 0 && relayUrl != url) {
      relayUrl = url;
      settings.putString("url", relayUrl);
      Serial.println("Saved a new relay address");
    }
    const Path next = same(wanted, "relay") ? Path::Relay : same(wanted, "direct") ? Path::Direct : path;
    if (next != path && !activePart && (next == Path::Direct || relayUrl.length())) {
      sendStatus();
      delay(150);
      switchPath(next);  // saved only once the gateway is reached there
    }
  } else if (same(type, "ota_begin")) {
    if (activePart || !number(message["size"], 1, 4194304)) {
      reply("failed", "BUSY");
      return;
    }
    const char *error = ota::begin(message["size"].as<size_t>(), message["sha256"].as<const char *>());
    reply(error ? "failed" : "ready", error ? error : "");
  } else if (same(type, "ota_end")) {
    const char *error = ota::finish();
    reply(error ? "failed" : "verified", error ? error : "");
    if (!error) {
      Serial.println("Update verified, restarting");
      delay(600);
      ESP.restart();
    }
  } else if (same(type, "ota_abort")) {
    ota::abort();
  }
}

// One encrypted message from either transport. Anything unauthentic is ignored.
void handleSealed(const uint8_t *sealed, size_t length) {
  const uint8_t *boot = nullptr;
  const size_t size = secure::open(sealed, length, plain, sizeof(plain), &boot);
  if (!size) {
    Serial.println("Rejected a message that failed authentication");
    return;
  }
  const bool current = memcmp(boot, station.bootId().bytes, 16) == 0;
  if (plain[0] == 0xF1) {  // firmware chunk: offset, then data
    if (!current || size < 6 || !station.isLive()) return;
    const size_t offset = static_cast<size_t>(plain[1]) << 24 | plain[2] << 16 | plain[3] << 8 | plain[4];
    const char *error = ota::write(offset, plain + 5, size - 5);
    reply(error ? "failed" : "writing", error ? error : "");
    activityAt = millis();
    return;
  }
  JsonDocument input;
  if (deserializeJson(input, plain, size) || !input.is<JsonObject>()) return;
  JsonObjectConst message = input.as<JsonObjectConst>();
  const char *type = message["type"].as<const char *>();
  // Only a hello may arrive before the gateway knows this boot's identifier.
  static const uint8_t none[16] = {};
  if (!current && !(same(type, "hello") && memcmp(boot, none, 16) == 0)) return;
  if (!station.receive(message)) return;
  if (same(type, "config")) handleControl(message, Operation::Config);
  else if (same(type, "stop")) handleControl(message, Operation::Stop);
  else if (same(type, "inspect")) handleInspect(message);
  else handleManagement(message, type);
  if (same(type, "config") || same(type, "inspect") || same(type, "stop")) activityAt = millis();
}

void relayEvent(void *, esp_event_base_t, int32_t kind, void *data) {
  auto event = static_cast<esp_mqtt_event_handle_t>(data);
  if (kind == MQTT_EVENT_CONNECTED) {
    esp_mqtt_client_subscribe(event->client, "mct431/relay/down", 0);
    relayUp = true;
    Serial.println("Relay connected");
  } else if (kind == MQTT_EVENT_DISCONNECTED) {
    if (relayUp) Serial.println("Relay disconnected");
    relayUp = false;
  } else if (kind == MQTT_EVENT_ERROR) {
    auto error = event->error_handle;
    Serial.printf("Relay error: type %d, TLS 0x%x, socket %d, broker code %d\n", error->error_type,
                  error->esp_tls_last_esp_err, error->esp_transport_sock_errno, error->connect_return_code);
  } else if (kind == MQTT_EVENT_DATA && !event->retain && event->data_len == event->total_data_len &&
             event->data_len > 0 && event->data_len <= static_cast<int>(MAX_FRAME)) {
    auto packet = static_cast<Packet *>(malloc(sizeof(Packet) + event->data_len));
    if (!packet) return;
    packet->length = event->data_len;
    memcpy(packet->data, event->data, event->data_len);
    if (xQueueSend(relayInbox, &packet, 0) != pdTRUE) free(packet);
  }
}

void serviceRelay(uint32_t now) {
  if (!relay) {
    esp_mqtt_client_config_t cfg = {};
    cfg.uri = relayUrl.c_str();
    cfg.username = "relay_b";
    cfg.password = RELAY_PASSWORD;
    cfg.client_id = "mct431-inspection-relay";
    cfg.crt_bundle_attach = esp_crt_bundle_attach;  // verify the public certificate
    cfg.buffer_size = MAX_FRAME + 256;
    cfg.keepalive = 20;
    relay = esp_mqtt_client_init(&cfg);
    if (!relay) return;
    esp_mqtt_client_register_event(relay, MQTT_EVENT_ANY, relayEvent, nullptr);
    esp_mqtt_client_start(relay);
  }
  Packet *packet;
  while (relay && path == Path::Relay && xQueueReceive(relayInbox, &packet, 0) == pdTRUE) {
    handleSealed(packet->data, packet->length);
    free(packet);
  }
  if (relayUp && !station.isBound() && elapsed(now, announcedAt, 2000)) {
    announcedAt = now;
    JsonDocument message;
    message["v"] = 1;
    message["type"] = "announce";
    sendMessage(message);
  }
}

bool pollTcp(uint32_t now) {
  if (prefixRead && elapsed(now, frameBegan, 3000)) return false;
  for (size_t budget = 16; budget && tcp.available() > 0 && !writeFailed; --budget) {
    if (prefixRead < 4) {
      const int byte = tcp.read();
      if (byte < 0) break;
      if (!prefixRead) frameBegan = now;
      frameLength = (frameLength << 8) | static_cast<uint8_t>(byte);
      if (++prefixRead == 4 && (!frameLength || frameLength > MAX_FRAME)) return false;
      ++budget;
      continue;
    }
    const int count = tcp.read(inbound + bodyRead, frameLength - bodyRead);
    if (count <= 0) break;
    bodyRead += count;
    if (bodyRead < frameLength) continue;
    const bool record = (frameLength == 26 || frameLength == 74 || frameLength == 138) &&
                        inbound[0] != secure::MAGIC;
    if (record) {  // benchmark records stay as in Milestone 2
      if (validTest(inbound, frameLength)) {
        uint8_t echo[142] = {0, 0, 0, static_cast<uint8_t>(frameLength)};
        memcpy(echo + 4, inbound, frameLength);
        if (tcp.write(echo, frameLength + 4) != frameLength + 4) return false;
      }
      activityAt = millis();
    } else {
      handleSealed(inbound, frameLength);
    }
    if (!linkActive) return true;  // the message switched networks
    prefixRead = bodyRead = frameLength = 0;
  }
  return true;
}

void serviceDirect(uint32_t now) {
  if (!servicesRunning) {
    benchmark::start(HOME_IP);
    servicesRunning = true;
  }
  benchmark::pollUdp();
  benchmark::pollModbus();
  if (!linkActive) {
    if (!elapsed(now, lastDialAt, reconnectMs)) return;
    lastDialAt = now;
    IPAddress gateway;
    if (gateway.fromString(HOME_IP) && tcp.connect(gateway, GATEWAY_PORT, 500)) {
      tcp.setNoDelay(true);
      linkActive = true;
      reconnectMs = 1000;
      Serial.println("Gateway TCP connected");
    } else if (reconnectMs < 4000) {
      reconnectMs *= 2;
    }
    return;
  }
  if (!tcp.connected() || writeFailed || !pollTcp(now)) dropLink(now);
}

// Network drop: keep trying for a while, then sleep and back off instead of flooding.
void watchLink(uint32_t now) {
  if (station.isLive()) {
    lostAt = now;
    networkFailures = 0;
    if (!statusSent) {
      statusSent = true;
      if (pendingImage && esp_ota_mark_app_valid_cancel_rollback() == ESP_OK) {
        pendingImage = false;
        Serial.println("New firmware reached the gateway and is now confirmed");
      }
      settings.putUChar("path", static_cast<uint8_t>(path));
      sendStatus();
    }
    return;
  }
  if (!elapsed(now, lostAt, path == Path::Relay ? 45000 : 25000)) return;
  if (networkFailures < 250) ++networkFailures;
  deepSleep(Nap::Network, networkFailures == 1 ? 15 : networkFailures == 2 ? 30 : 60);
}

void serviceButton(uint32_t now) {
  static bool released = false;
  static uint32_t pressedAt = 0;
  if (digitalRead(BOOT_BUTTON) == HIGH) {
    released = true;
    pressedAt = 0;
  } else if (released) {
    if (!pressedAt) pressedAt = now;
    if (elapsed(now, pressedAt, 80)) {
      released = false;
      sensorFailed = true;
      Serial.println("BOOT pressed: simulated sensor failure");
      if (station.isLive()) sendStatus();
      deepSleep(Nap::Sensor, SENSOR_CHECK_S);
    }
  }
}

// Physical-access setup when the board cannot be reached over either network.
void serviceSerial() {
  if (!Serial.available()) return;
  String line = Serial.readStringUntil('\n');
  line.trim();
  if (line == "relay " + relayUrl) {
    Serial.println("Relay address unchanged");
  } else if (line.startsWith("relay wss://")) {
    relayUrl = line.substring(6);
    settings.putString("url", relayUrl);
    Serial.println("Saved a new relay address");
    if (path == Path::Relay) {
      networkFailures = 0;
      switchPath(path);
    }
  } else if (line == "path direct") {
    settings.putUChar("path", 0);
    switchPath(Path::Direct);
  } else if (line == "path relay" && relayUrl.length()) {
    settings.putUChar("path", 1);
    switchPath(Path::Relay);
  }
}

void serviceLink(uint32_t now) {
#ifdef BAD_IMAGE
  return;  // rollback test: an image that never reaches the gateway
#endif
  watchLink(now);
  static int reported = -1;
  if (reported != WiFi.status()) {
    reported = WiFi.status();
    if (reported == WL_CONNECTED) Serial.printf("Wi-Fi joined, address %s\n", WiFi.localIP().toString().c_str());
    else Serial.printf("Wi-Fi not joined (status %d)\n", reported);
  }
  if (WiFi.status() != WL_CONNECTED) {
    if (linkActive || (path == Path::Relay && station.isBound())) dropLink(now);
    if (relay) stopRelay();
    if (servicesRunning) {
      benchmark::stop();
      servicesRunning = false;
      joinNetwork();
    } else if (elapsed(now, joinAt, 12000)) {
      WiFi.disconnect();
      joinNetwork();
    }
  } else if (path == Path::Relay) {
    serviceRelay(now);
  } else {
    serviceDirect(now);
  }
  station.tick(millis());
  pollInspection(millis());
}
}  // namespace

void setup() {
  Serial.begin(115200);
  Serial.setTimeout(100);
  pinMode(BOOT_BUTTON, INPUT_PULLUP);
  rtc_gpio_deinit(GPIO_NUM_0);
  pinMode(BOOT_BUTTON, INPUT_PULLUP);
  const esp_sleep_wakeup_cause_t cause = esp_sleep_get_wakeup_cause();
  if (cause == ESP_SLEEP_WAKEUP_EXT0 && sensorFailed) sensorFailed = false;  // BOOT clears the fault
  quietCheck = cause == ESP_SLEEP_WAKEUP_TIMER && lastNap == Nap::Inactivity;
  pendingImage = ota::pendingVerification();
  station.begin();
  if (!secure::begin(LINK_KEY)) Serial.println("LINK_KEY is invalid");
  relayInbox = xQueueCreate(8, sizeof(Packet *));
  settings.begin("mct431", false);
  relayUrl = settings.getString("url", "");
  path = settings.getUChar("path", 0) == 1 && relayUrl.length() ? Path::Relay : Path::Direct;
  // After three failed attempts, spend one in four on the other network.
  if (networkFailures % 4 == 3 && relayUrl.length()) path = path == Path::Direct ? Path::Relay : Path::Direct;
  station.deadline = path == Path::Relay ? RELAY_DEADLINE_MS : DEADLINE_MS;
  WiFi.persistent(false);
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);
  WiFi.setAutoReconnect(false);
  Serial.printf("Inspection station booted, firmware %s, %s path, woke from %s\n", FIRMWARE_TAG + 9,
                path == Path::Relay ? "relay" : "direct",
                cause == ESP_SLEEP_WAKEUP_TIMER ? "sleep timer" : cause == ESP_SLEEP_WAKEUP_EXT0 ? "BOOT" : "reset");
  lostAt = activityAt = millis();
  joinNetwork();
}

void loop() {
  const uint32_t now = millis();
  if (pendingImage && now > UNCONFIRMED_LIMIT_MS) {
    Serial.println("New firmware never reached the gateway, rolling back");
    Serial.flush();
    esp_ota_mark_app_invalid_rollback_and_reboot();
  }
  serviceButton(now);
  serviceSerial();
  serviceLink(millis());
  delay(1);
}
