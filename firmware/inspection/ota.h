#pragma once
// Firmware update over the encrypted station link: size and SHA-256 are checked
// before the new slot is selected, and the image must reach the gateway to stay.
#include <Arduino.h>
#include <Update.h>
#include <esp_ota_ops.h>
#include <mbedtls/sha256.h>
#include <cstring>

namespace ota {
static bool active = false;
static size_t total = 0, written = 0;
static char expected[65];
static mbedtls_sha256_context digest;

inline void abort() {
  if (!active) return;
  Update.abort();
  mbedtls_sha256_free(&digest);
  active = false;
}

inline const char *begin(size_t size, const char *sha) {
  abort();
  if (!sha || strlen(sha) != 64) return "BAD_DIGEST";
  if (!Update.begin(size, U_FLASH)) return "NO_SPACE";
  strcpy(expected, sha);
  total = size;
  written = 0;
  mbedtls_sha256_init(&digest);
  mbedtls_sha256_starts_ret(&digest, 0);
  active = true;
  return nullptr;
}

// Chunks arrive in order; a repeat or a gap is ignored and the offset is reported again.
inline const char *write(size_t offset, uint8_t *data, size_t length) {
  if (!active) return "NOT_STARTED";
  if (offset != written) return nullptr;
  if (written + length > total || Update.write(data, length) != length) {
    abort();
    return "WRITE_FAILED";
  }
  mbedtls_sha256_update_ret(&digest, data, length);
  written += length;
  return nullptr;
}

inline const char *finish() {
  if (!active) return "NOT_STARTED";
  uint8_t hash[32];
  char hex[65];
  mbedtls_sha256_finish_ret(&digest, hash);
  for (int i = 0; i < 32; ++i) snprintf(hex + 2 * i, 3, "%02x", hash[i]);
  const bool matches = written == total && strcmp(hex, expected) == 0;
  if (!matches) {
    abort();
    return "BAD_DIGEST";
  }
  mbedtls_sha256_free(&digest);
  active = false;
  return Update.end(true) ? nullptr : "BAD_IMAGE";
}

inline bool pendingVerification() {
  esp_ota_img_states_t state;
  return esp_ota_get_state_partition(esp_ota_get_running_partition(), &state) == ESP_OK &&
         state == ESP_OTA_IMG_PENDING_VERIFY;
}
}  // namespace ota
