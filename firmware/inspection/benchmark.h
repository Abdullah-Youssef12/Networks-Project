#pragma once
#include "../atr.h"
#include <WiFiUdp.h>
#include <mqtt_client.h>
#include "local.h"

namespace benchmark {
WiFiUDP udp;
WiFiServer server(502);
WiFiClient client;
esp_mqtt_client_handle_t broker = nullptr;
constexpr char request[] = "mct431/benchmark/request";
constexpr char response[] = "mct431/benchmark/response";

void mqttEvent(void *, esp_event_base_t, int32_t kind, void *ptr) {
  auto event = static_cast<esp_mqtt_event_handle_t>(ptr);
  if (kind == MQTT_EVENT_CONNECTED) {
    esp_mqtt_client_subscribe(event->client, request, 1);
  } else if (kind == MQTT_EVENT_DATA && event->topic_len == sizeof(request)-1 &&
             !memcmp(event->topic, request, sizeof(request)-1) &&
             event->data_len == event->total_data_len && !event->retain &&
             validTest(reinterpret_cast<uint8_t *>(event->data), event->data_len)) {
    esp_mqtt_client_publish(event->client, response, event->data, event->data_len, event->qos, 0);
  }
}

void start(const char *host) {
  udp.begin(9001);
  server.begin();
  esp_mqtt_client_config_t cfg = {};
  cfg.host = host;
  cfg.port = 1883;
  cfg.username = "esp";
  cfg.password = BROKER_PASSWORD;
  cfg.client_id = "mct431-inspection";
  broker = esp_mqtt_client_init(&cfg);
  if (broker) {
    esp_mqtt_client_register_event(broker, MQTT_EVENT_ANY, mqttEvent, nullptr);
    esp_mqtt_client_start(broker);
  }
}

void stop() {
  udp.stop();
  client.stop();
  server.end();
  if (broker) {
    esp_mqtt_client_destroy(broker);
    broker = nullptr;
  }
}

void pollUdp() {
  uint8_t bytes[139];
  if (!udp.parsePacket()) return;
  int count = udp.read(bytes, sizeof(bytes));
  if (count > 0 && validTest(bytes, count)) {
    udp.beginPacket(udp.remoteIP(), udp.remotePort());
    udp.write(bytes, count);
    udp.endPacket();
  }
}

// FC16 writes [trigger, ATR] at 0. FC03 reads [accepted, error, completed seq, ATR] at 100.
uint8_t result[146] = {};
size_t availableResult = 0;
uint8_t packet[160];
size_t used = 0;
uint32_t began = 0;

void processModbus() {
  uint8_t fn = packet[7];
  uint16_t address = read16(packet+8);
  uint16_t words = read16(packet+10);
  size_t size = 0;
  if (fn == 16 && address == 0 && words >= 14 && words <= 70 &&
      used == 13 + 2 * words && packet[12] == 2 * words && read16(packet+13) == 1) {
    const uint8_t *atr = packet + 15;
    memset(result, 0, sizeof(result));
    availableResult = used - 15 + 8;
    if (validTest(atr, used - 15)) {
      result[1] = 1;
      memcpy(result+4, atr+2, 4);
      memcpy(result+8, atr, used-15);
    } else {
      result[3] = 1;
    }
    size = 12;
  } else if (fn == 3 && address == 100 && words && used == 12 && 2 * words <= availableResult) {
    packet[8] = 2 * words;
    memcpy(packet+9, result, 2 * words);
    size = 9 + 2 * words;
  } else {
    packet[7] |= 0x80;
    packet[8] = 2;
    size = 9;
  }
  packet[4] = 0;
  packet[5] = size - 6;
  if (client.write(packet, size) != size) client.stop();
}

void pollModbus() {
  if (!client.connected()) {
    client = server.available();
    used = availableResult = 0;
    if (client) client.setNoDelay(true);
    return;
  }
  if (used && millis() - began > 1000) {
    client.stop();
    return;
  }
  for (int budget = 0; budget < 8 && client.available(); ++budget) {
    if (!used) began = millis();
    const size_t target = used < 7 ? 7 : 6 + read16(packet + 4);
    const int count = client.read(packet + used, target - used);
    if (count <= 0) break;
    used += count;
    if (used < 7) continue;
    size_t total = 6 + read16(packet+4);
    if (total > sizeof(packet) || total < 12 || read16(packet+2) || packet[6] != 1) {
      client.stop();
      return;
    }
    if (used == total) {
      processModbus();
      used = 0;
    }
  }
}
}
