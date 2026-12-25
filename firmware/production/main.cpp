#include "../station.h"
#include "../atr.h"

namespace {
constexpr uint8_t END = 0xC0, ESC = 0xDB, ESC_END = 0xDC, ESC_ESC = 0xDD;
constexpr size_t ATR_OVERHEAD = 10;
constexpr uint8_t MAX_SENDS = 3;

void writeEscaped(uint8_t byte) {
  if (byte == END || byte == ESC) {
    Serial.write(ESC);
    Serial.write(byte == END ? ESC_END : ESC_ESC);
  } else {
    Serial.write(byte);
  }
}

bool sendSerial(JsonDocument &message) {
  static uint32_t sequence = 0;
  uint8_t frame[MAX_BODY + ATR_OVERHEAD];
  const size_t length = measureJson(message);
  if (!length || length > MAX_BODY) return false;
  frame[0] = frame[1] = 0;
  for (size_t i = 0; i < 4; ++i) frame[2 + i] = sequence >> (8 * (3 - i));
  ++sequence;
  frame[6] = length >> 8;
  frame[7] = length;
  serializeJson(message, reinterpret_cast<char *>(frame + 8), length + 1);
  const uint16_t crc = crc16(frame, length + 8);
  frame[length + 8] = crc >> 8;
  frame[length + 9] = crc;
  Serial.write(END);
  for (size_t i = 0; i < length + ATR_OVERHEAD; ++i) writeEscaped(frame[i]);
  Serial.write(END);
  return true;
}

enum class Phase { Unconfigured, Configured, Running, Paused, Closed };

Phase phase = Phase::Unconfigured;
CommandLedger commands;
Command *pauseCommand = nullptr;
Id batch;
bool batchKnown = false;
uint32_t productionMs = 0, lastPartAt = 0;
uint16_t target = 0, produced = 0;
bool pendingPart = false;
uint32_t partSentAt = 0;
uint8_t sends = 0;

void resetBatch() {
  phase = Phase::Unconfigured;
  batchKnown = false;
  pendingPart = false;
  pauseCommand = nullptr;
  commands.clear();
}

void onExpiry() {}
Station station("A", sendSerial, resetBatch, onExpiry);

void settlePart(const char *error = nullptr, bool stopProduction = true) {
  pendingPart = false;
  if (pauseCommand) {
    station.finish(*pauseCommand, error);
    pauseCommand = nullptr;
  }
  if (error && stopProduction) phase = Phase::Closed;
}

const char *admission(const Request &request) {
  if (request.operation == Operation::Config)
    return phase == Phase::Unconfigured ? nullptr : "BAD_STATE";
  if (request.operation == Operation::Stop)
    return batchKnown && !(batch == request.batch) ? "STALE_BATCH" : nullptr;
  if (!batchKnown || !(batch == request.batch)) return "STALE_BATCH";
  switch (request.operation) {
    case Operation::Start: return phase == Phase::Configured ? nullptr : "BAD_STATE";
    case Operation::Pause: return phase == Phase::Running ? nullptr : "BAD_STATE";
    case Operation::Resume: return phase == Phase::Paused && !pauseCommand ? nullptr : "BAD_STATE";
    default: return "BAD_STATE";
  }
}

void handleCommand(JsonObjectConst message, Operation operation) {
  Request request;
  if (!identify(message, operation, request)) return;
  const bool valid = operation == Operation::Config ? readConfig(message, 'A', request)
                                                    : message.size() == 6;
  station.ack(request, "delivered");
  if (!valid) {
    station.ack(request, "rejected", "BAD_CONFIG");
    return;
  }
  if (station.replay(commands, request)) return;
  Command *entry = commands.add(request);
  if (!entry) {
    station.ack(request, "rejected", "DEVICE_ERROR");
    return;
  }
  entry->rejection = admission(request);
  if (entry->rejection) {
    station.ack(request, "rejected", entry->rejection);
    return;
  }
  station.ack(request, "accepted");
  switch (operation) {
    case Operation::Config:
      batch = request.batch;
      batchKnown = true;
      target = request.target;
      productionMs = request.duration;
      produced = request.firstPart - 1;
      phase = Phase::Configured;
      break;
    case Operation::Start:
      phase = Phase::Running;
      lastPartAt = millis();
      break;
    case Operation::Pause:
      phase = Phase::Paused;
      if (pendingPart) {
        pauseCommand = entry;
        return;
      }
      break;
    case Operation::Resume:
      phase = Phase::Running;
      lastPartAt = millis();
      break;
    case Operation::Stop:
      settlePart("CANCELLED", false);
      batch = request.batch;
      batchKnown = true;
      phase = Phase::Closed;
      break;
    default: break;
  }
  station.finish(*entry);
}

void handlePartAck(JsonObjectConst message) {
  Id partBatch;
  if (!pendingPart || message.size() != 9 || !same(message["for_type"].as<const char *>(), "part") ||
      !Id::parse(message["batch_id"].as<const char *>(), partBatch) || !(partBatch == batch) ||
      !number(message["part_id"], produced, produced) || message["error"].isUnbound()) return;
  const char *stage = message["stage"].as<const char *>();
  if (same(stage, "accepted") && message["error"].isNull()) {
    settlePart();
  } else if (same(stage, "rejected") && message["error"].is<JsonObjectConst>()) {
    settlePart("DEVICE_ERROR");
  }
}

void handleFrame(const uint8_t *frame, size_t frameSize) {
  if (frameSize <= ATR_OVERHEAD) return;
  if (read16(frame)) {
    // A finished batch leaves the phase Running, so look for parts still to make or report.
    const bool producing = (phase == Phase::Running || phase == Phase::Paused) &&
                           (produced < target || pendingPart);
    if (!producing && validTest(frame, frameSize)) {
      Serial.write(END);
      for (size_t i = 0; i < frameSize; ++i) writeEscaped(frame[i]);
      Serial.write(END);
    }
    return;
  }
  const size_t length = read16(frame + 6);
  if (frameSize != length + ATR_OVERHEAD || length > MAX_BODY ||
      crc16(frame, length + 8) != read16(frame + length + 8)) return;
  JsonDocument input;
  if (deserializeJson(input, frame + 8, length) || !input.is<JsonObject>()) return;
  JsonObjectConst message = input.as<JsonObjectConst>();
  if (!station.receive(message)) return;
  const char *kind = message["type"].as<const char *>();
  if (same(kind, "ack")) handlePartAck(message);
  else if (same(kind, "config")) handleCommand(message, Operation::Config);
  else if (same(kind, "start")) handleCommand(message, Operation::Start);
  else if (same(kind, "pause")) handleCommand(message, Operation::Pause);
  else if (same(kind, "resume")) handleCommand(message, Operation::Resume);
  else if (same(kind, "stop")) handleCommand(message, Operation::Stop);
}

void pollSerial(uint32_t now) {
  static uint8_t frame[MAX_BODY + ATR_OVERHEAD];
  static size_t length = 0;
  static uint32_t began = 0;
  static bool synced = false, escaped = false, discard = false, assembling = false;
  if (assembling && elapsed(now, began, 1000)) discard = true;
  for (size_t remaining = 256; remaining && Serial.available() > 0; --remaining) {
    const int incoming = Serial.read();
    if (incoming < 0) break;
    uint8_t byte = incoming;
    if (byte == END) {
      if (synced && length && !escaped && !discard) handleFrame(frame, length);
      synced = true;
      length = 0;
      escaped = discard = assembling = false;
      continue;
    }
    if (!synced || discard) continue;
    if (!assembling) {
      began = now;
      assembling = true;
    }
    if (escaped) {
      escaped = false;
      if (byte == ESC_ESC) byte = ESC;
      else if (byte == ESC_END) byte = END;
      else {
        discard = true;
        continue;
      }
    } else if (byte == ESC) {
      escaped = true;
      continue;
    }
    if (length == sizeof(frame)) discard = true;
    else frame[length++] = byte;
  }
}

void sendPart(uint32_t now) {
  JsonDocument message;
  station.envelope(message, "part");
  message["batch_id"] = batch.text();
  message["part_id"] = produced;
  sendSerial(message);
  ++sends;
  partSentAt = now;
}

void pollProduction(uint32_t now) {
  if (pendingPart) {
    if (elapsed(now, partSentAt, 1000)) {
      if (sends == MAX_SENDS) settlePart("DEVICE_ERROR");
      else sendPart(now);
    }
    return;
  }
  if (phase == Phase::Running && produced < target && elapsed(now, lastPartAt, productionMs)) {
    ++produced;
    sends = 0;
    pendingPart = true;
    lastPartAt = now;
    sendPart(now);
  }
}
}  // namespace

void setup() {
  Serial.begin(115200);
  station.begin();
}

void loop() {
  station.tick(millis());
  pollSerial(millis());
  pollProduction(millis());
  delay(1);
}