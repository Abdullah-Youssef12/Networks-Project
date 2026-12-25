#pragma once

#include <Arduino.h>
#include <ArduinoJson.h>
#include <esp_system.h>
#include <cstring>

constexpr size_t MAX_BODY = 1024;
constexpr uint32_t HEARTBEAT_MS = 1000;
constexpr uint32_t DEADLINE_MS = 3000;
constexpr uint16_t MAX_PARTS = 1000;

inline bool same(const char *left, const char *right) {
  return left && right && strcmp(left, right) == 0;
}

inline int nibble(char ch) {
  if (ch >= '0' && ch <= '9') return ch - '0';
  if (ch >= 'a' && ch <= 'f') return ch - 'a' + 10;
  return -1;
}

struct Id {
  uint8_t bytes[16]{};

  static bool parse(const char *text, Id &id) {
    if (!text || strlen(text) != 32) return false;
    for (size_t i = 0; i < sizeof(id.bytes); ++i) {
      const int high = nibble(text[2 * i]);
      const int low = nibble(text[2 * i + 1]);
      if (high < 0 || low < 0) return false;
      id.bytes[i] = static_cast<uint8_t>((high << 4) | low);
    }
    return true;
  }

  bool operator==(const Id &other) const {
    return memcmp(bytes, other.bytes, sizeof(bytes)) == 0;
  }

  String text() const {
    static const char hex[] = "0123456789abcdef";
    char result[33];
    for (size_t i = 0; i < sizeof(bytes); ++i) {
      result[i * 2] = hex[bytes[i] >> 4];
      result[i * 2 + 1] = hex[bytes[i] & 15];
    }
    result[32] = '\0';
    return String(result);
  }
};

enum class Operation { Config, Start, Pause, Resume, Stop, Inspect };

inline const char *operationName(Operation kind) {
  switch (kind) {
    case Operation::Config: return "config";
    case Operation::Start: return "start";
    case Operation::Pause: return "pause";
    case Operation::Resume: return "resume";
    case Operation::Stop: return "stop";
    case Operation::Inspect: return "inspect";
  }
  return "";
}

struct Request {
  Operation operation;
  Id id;
  Id batch;
  uint16_t part = 0;
  uint16_t target = 0;
  uint16_t firstPart = 1;  // A only: later than 1 when a batch is resumed
  uint32_t duration = 0;
  int32_t k = 0;
  int32_t n = 0;

  bool operator==(const Request &other) const {
    return operation == other.operation && id == other.id && batch == other.batch &&
           part == other.part && target == other.target && duration == other.duration &&
           k == other.k && n == other.n && firstPart == other.firstPart;
  }
};

inline bool elapsed(uint32_t now, uint32_t since, uint32_t duration) {
  return now - since >= duration;
}

inline bool number(JsonVariantConst value, int64_t min, int64_t max) {
  return value.is<int64_t>() && value.as<int64_t>() >= min && value.as<int64_t>() <= max;
}

inline bool identify(JsonObjectConst message, Operation operation, Request &request) {
  request.operation = operation;
  return Id::parse(message["batch_id"].as<const char *>(), request.batch) &&
         Id::parse(message[operation == Operation::Inspect ? "job_id" : "cmd_id"].as<const char *>(),
                   request.id);
}

inline bool readConfig(JsonObjectConst message, char device, Request &request) {
  const char *timeKey = device == 'A' ? "production_ms" : "inspection_ms";
  if (!number(message[timeKey], 1, 60000)) return false;
  request.duration = message[timeKey].as<uint32_t>();
  if (device == 'A') {
    if (message.size() != 9 || !number(message["target"], 1, MAX_PARTS) ||
        !number(message["first_part"], 1, message["target"].as<uint16_t>() + 1)) return false;
    request.target = message["target"].as<uint16_t>();
    request.firstPart = message["first_part"].as<uint16_t>();
  } else {
    if (message.size() != 9 || !number(message["k"], INT32_MIN, INT32_MAX) ||
        !number(message["n"], 1, INT32_MAX)) return false;
    request.k = message["k"].as<int32_t>();
    request.n = message["n"].as<int32_t>();
  }
  return true;
}

struct Command {
  Request request;
  bool finished = false;
  const char *rejection = nullptr;
  const char *failure = nullptr;
};

class CommandLedger {
 public:
  Command *find(const Id &id) {
    for (size_t i = 0; i < used; ++i) {
      if (entries[i].request.id == id) return &entries[i];
    }
    return nullptr;
  }

  Command *add(const Request &request) {
    // Reserve two entries for Stop, even if every ordinary slot has been used.
    const size_t limit = request.operation == Operation::Stop ? CAPACITY : CAPACITY - 2;
    if (used >= limit) return nullptr;
    Command &entry = entries[used++];
    entry = Command{};
    entry.request = request;
    return &entry;
  }

  void clear() { used = 0; }

 private:
  static constexpr size_t CAPACITY = 128;
  Command entries[CAPACITY];
  size_t used = 0;
};

class Station {
 public:
  using Send = bool (*)(JsonDocument &);
  using Reset = void (*)();

  Station(const char *device, Send send, Reset reset, Reset expired)
      : device(device), send(send), reset(reset), expired(expired) {}

  void begin() { esp_fill_random(boot.bytes, sizeof(boot.bytes)); }

  // A relayed link is slower than the LAN, so the inspector widens this.
  uint32_t deadline = DEADLINE_MS;
  const Id &bootId() const { return boot; }
  bool isBound() const { return bound; }
  bool isLive() const { return bound && receiveCounterSeen; }

  bool receive(JsonObjectConst message) {
    Id incoming;
    if (!number(message["v"], 1, 1) || !same(message["device"].as<const char *>(), device) ||
        !Id::parse(message["session_id"].as<const char *>(), incoming)) return false;
    const char *type = message["type"].as<const char *>();
    if (same(type, "hello")) {
      if (message.size() != 4) return false;
      if (!bound || !(session == incoming)) {
        if (isRetired(incoming)) return false;
        invalidate();
        if (retiredCount == MAX_RETIRED) return false;
        session = incoming;
        sessionText = session.text();
        bound = true;
        received = millis();
        sent = received;
        receiveCounterSeen = false;
        sendCounter = 0;
      }
      JsonDocument response;
      envelope(response, "hello");
      response["boot_id"] = boot.text();
      send(response);
      return false;
    }
    if (!bound || !(session == incoming)) return false;
    if (same(type, "heartbeat")) {
      if (message.size() == 5 && number(message["counter"], 0, UINT32_MAX)) {
        const uint32_t counter = message["counter"].as<uint32_t>();
        if (!receiveCounterSeen || counter > receiveCounter) {
          receiveCounterSeen = true;
          receiveCounter = counter;
          received = millis();
        }
      }
      return false;
    }
    return receiveCounterSeen;
  }

  void tick(uint32_t now) {
    if (!bound) return;
    if (elapsed(now, received, deadline)) {
      invalidate();
      expired();
      return;
    }
    if (elapsed(now, sent, HEARTBEAT_MS)) {
      sent = now;
      JsonDocument message;
      envelope(message, "heartbeat");
      message["counter"] = sendCounter++;
      send(message);
    }
  }

  void invalidate() {
    if (bound && retiredCount < MAX_RETIRED) retired[retiredCount++] = session;
    bound = false;
    sessionText = "";
    reset();
  }

  void envelope(JsonDocument &message, const char *type) const {
    message["v"] = 1;
    message["type"] = type;
    message["device"] = device;
    message["session_id"] = sessionText;
  }

  void ack(const Request &request, const char *stage, const char *error = nullptr) const {
    JsonDocument message;
    reference(message, request, "ack");
    message["stage"] = stage;
    setError(message, error);
    send(message);
  }

  void complete(const Request &request, const char *error = nullptr,
                const char *verdict = nullptr) const {
    JsonDocument message;
    reference(message, request, "done");
    setError(message, error);
    if (error) {
      message["result"] = nullptr;
    } else {
      JsonObject result = message["result"].to<JsonObject>();
      if (request.operation == Operation::Config) {
        if (*device == 'A') {
          result["target"] = request.target;
          result["production_ms"] = request.duration;
          result["first_part"] = request.firstPart;
        } else {
          result["inspection_ms"] = request.duration;
          result["k"] = request.k;
          result["n"] = request.n;
        }
      } else if (verdict) {
        result["verdict"] = verdict;
      } else {
        result["ok"] = true;
      }
    }
    send(message);
  }

  bool replay(CommandLedger &ledger, const Request &request) const {
    const Command *entry = ledger.find(request.id);
    if (!entry) return false;
    if (!(entry->request == request)) {
      ack(request, "rejected", "ID_CONFLICT");
    } else if (entry->rejection) {
      ack(request, "rejected", entry->rejection);
    } else {
      ack(request, "accepted");
      if (entry->finished) complete(request, entry->failure);
    }
    return true;
  }

  void finish(Command &entry, const char *error = nullptr) const {
    entry.finished = true;
    entry.failure = error;
    complete(entry.request, error);
  }

 private:
  static constexpr size_t MAX_RETIRED = 256;
  const char *device;
  Send send;
  Reset reset;
  Reset expired;
  Id boot, session, retired[MAX_RETIRED];
  size_t retiredCount = 0;
  String sessionText;
  bool bound = false;
  bool receiveCounterSeen = false;
  uint32_t received = 0, sent = 0, receiveCounter = 0, sendCounter = 0;

  bool isRetired(const Id &id) const {
    for (size_t i = 0; i < retiredCount; ++i) {
      if (retired[i] == id) return true;
    }
    return false;
  }

  void reference(JsonDocument &message, const Request &request, const char *type) const {
    envelope(message, type);
    message["batch_id"] = request.batch.text();
    message["for_type"] = operationName(request.operation);
    if (request.operation == Operation::Inspect) {
      message["job_id"] = request.id.text();
      message["part_id"] = request.part;
    } else {
      message["cmd_id"] = request.id.text();
    }
  }

  static void setError(JsonDocument &message, const char *error) {
    if (error) message["error"].to<JsonObject>()["code"] = error;
    else message["error"] = nullptr;
  }
};