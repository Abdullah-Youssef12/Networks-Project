#pragma once
#include <Arduino.h>

uint16_t crc16(const uint8_t *data, size_t length) {
  uint16_t crc = 0xFFFF;
  while (length--) {
    crc ^= static_cast<uint16_t>(*data++) << 8;
    for (int bit = 0; bit < 8; ++bit) {
      crc = (crc & 0x8000) ? (crc << 1) ^ 0x1021 : crc << 1;
    }
  }
  return crc;
}

uint16_t read16(const uint8_t *data) {
  return (static_cast<uint16_t>(data[0]) << 8) | data[1];
}

bool validTest(const uint8_t *data, size_t size) {
  if (size < 10 || !read16(data)) return false;
  size_t length = read16(data + 6);
  if ((length != 16 && length != 64 && length != 128) || size != length + 10) return false;
  if (crc16(data, size - 2) != read16(data + size - 2)) return false;
  for (size_t i = 0; i < length; i++) {
    if (data[8 + i] != static_cast<uint8_t>(data[5] + i)) return false;
  }
  return true;
}
