#include <WiFi.h>
#include <lwip/sockets.h>
#include <cerrno>
#include "../station.h"
#include "secrets.h"
#include "benchmark.h"

namespace {
WiFiClient tcp;
bool homeNetwork = true;
bool servicesRunning = false;
uint32_t joiningSince = 0;

void joinNetwork() {
  joiningSince = millis();
  WiFi.begin(homeNetwork ? HOME_SSID : WIFI_SSID, homeNetwork ? HOME_PASSWORD : WIFI_PASSWORD);
}
bool linkActive = false;
bool writeFailed = false;
uint32_t lastDialAt = 0, reconnectMs = 1000;
uint32_t frameBegan = 0, frameLength = 0;
size_t prefixRead = 0, bodyRead = 0;
char body[MAX_BODY];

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
  for (auto &job : jobs) job.verdict = Verdict::Empty;
}

bool sendTcp(JsonDocument &message) {
  const size_t length = measureJson(message);
  if (!length || length > MAX_BODY || !linkActive || writeFailed) return false;
  uint8_t frame[MAX_BODY + 5];
  for (size_t i = 0; i < 4; ++i) frame[i] = length >> (8 * (3 - i));
  serializeJson(message, reinterpret_cast<char *>(frame + 4), length + 1);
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

void expireLink() { writeFailed = true; }
Station station("B", sendTcp, resetBatch, expireLink);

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

bool handleBody() {
  if (frameLength == 26 || frameLength == 74 || frameLength == 138) {
    auto bytes = reinterpret_cast<uint8_t *>(body);
    if (validTest(bytes, frameLength)) {
      uint8_t reply[142] = {0, 0, 0, static_cast<uint8_t>(frameLength)};
      memcpy(reply + 4, bytes, frameLength);
      return tcp.write(reply, frameLength + 4) == frameLength + 4;
    }
    if (body[0] != '{') return true;
  }
  JsonDocument input;
  if (deserializeJson(input, body, frameLength) || !input.is<JsonObject>()) return false;
  JsonObjectConst message = input.as<JsonObjectConst>();
  if (!station.receive(message)) return true;
  const char *type = message["type"].as<const char *>();
  if (same(type, "config")) handleControl(message, Operation::Config);
  else if (same(type, "stop")) handleControl(message, Operation::Stop);
  else if (same(type, "inspect")) handleInspect(message);
  return true;
}

void resetParser() {
  prefixRead = bodyRead = frameLength = 0;
}

bool pollTcp(uint32_t now) {
  if (prefixRead && elapsed(now, frameBegan, 1000)) return false;
  for (size_t budget = 4096; budget && tcp.available() > 0 && !writeFailed; --budget) {
    const int byte = tcp.read();
    if (byte < 0) break;
    if (prefixRead < 4) {
      if (!prefixRead) frameBegan = now;
      frameLength = (frameLength << 8) | static_cast<uint8_t>(byte);
      if (++prefixRead == 4 && (!frameLength || frameLength > MAX_BODY)) return false;
    } else {
      body[bodyRead++] = byte;
      if (bodyRead == frameLength) {
        if (!handleBody()) return false;
        resetParser();
      }
    }
  }
  return true;
}

void dropLink(uint32_t now) {
  tcp.stop();
  station.invalidate();
  resetParser();
  linkActive = writeFailed = false;
  lastDialAt = now;
  Serial.println("Gateway TCP disconnected");
}

void serviceLink(uint32_t now) {
  if (WiFi.status() != WL_CONNECTED) {
    if (linkActive) dropLink(now);
    if (servicesRunning) {
      benchmark::stop();
      servicesRunning = false;
      joinNetwork();
    } else if (elapsed(now, joiningSince, 12000)) {
      WiFi.disconnect();
      homeNetwork = !homeNetwork;
      joinNetwork();
    }
    return;
  }
  if (!servicesRunning) {
    benchmark::start(homeNetwork ? HOME_IP : GATEWAY_IP);
    servicesRunning = true;
    Serial.print("Inspector LAN address ");
    Serial.println(WiFi.localIP());
  }
  benchmark::pollUdp();
  benchmark::pollModbus();
  if (!linkActive) {
    if (!elapsed(now, lastDialAt, reconnectMs)) return;
    lastDialAt = now;
    IPAddress gateway;
    if (gateway.fromString(homeNetwork ? HOME_IP : GATEWAY_IP) && tcp.connect(gateway, GATEWAY_PORT, 500)) {
      tcp.setNoDelay(true);
      linkActive = true;
      reconnectMs = 1000;
      Serial.println("Gateway TCP connected");
    } else if (reconnectMs < 4000) {
      reconnectMs *= 2;
    }
    return;
  }
  station.tick(now);
  if (!tcp.connected() || writeFailed || !pollTcp(now)) {
    dropLink(now);
    return;
  }
  pollInspection(millis());
}
}  // namespace

void setup() {
  Serial.begin(115200);
  station.begin();
  WiFi.persistent(false);
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);
  WiFi.setAutoReconnect(false);
  Serial.println("Inspection station booted");
  joinNetwork();
}

void loop() {
  serviceLink(millis());
  delay(1);
}