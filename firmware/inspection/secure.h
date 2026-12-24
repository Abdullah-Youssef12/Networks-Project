#pragma once
// AES-256-GCM envelope; layout and rules match gateway/secure.py.
// 0xE1 | boot ID (16) | nonce (12) | ciphertext | tag (16)
#include <Arduino.h>
#include <esp_system.h>
#include <mbedtls/gcm.h>
#include <cstring>

namespace secure {
constexpr uint8_t MAGIC = 0xE1;
constexpr size_t HEAD = 17, NONCE = 12, TAG = 16, OVERHEAD = HEAD + NONCE + TAG;

static mbedtls_gcm_context context;

inline bool begin(const char *hex) {
  uint8_t key[32];
  if (strlen(hex) != 64) return false;
  for (size_t i = 0; i < 32; ++i) {
    char pair[3] = {hex[2 * i], hex[2 * i + 1], 0};
    key[i] = strtoul(pair, nullptr, 16);
  }
  mbedtls_gcm_init(&context);
  return mbedtls_gcm_setkey(&context, MBEDTLS_CIPHER_ID_AES, key, 256) == 0;
}

inline void authenticated(uint8_t *aad, char sender, const uint8_t *head) {
  memcpy(aad, "mct431", 6);
  aad[6] = sender;
  memcpy(aad + 7, head, HEAD);
}

// out needs length + OVERHEAD bytes.
inline size_t seal(const uint8_t *plain, size_t length, const uint8_t *boot, uint8_t *out) {
  out[0] = MAGIC;
  memcpy(out + 1, boot, 16);
  esp_fill_random(out + HEAD, NONCE);  // the radio is on, so this is the hardware RNG
  uint8_t aad[7 + HEAD];
  authenticated(aad, 'B', out);
  const int failed = mbedtls_gcm_crypt_and_tag(&context, MBEDTLS_GCM_ENCRYPT, length, out + HEAD, NONCE,
      aad, sizeof(aad), plain, out + HEAD + NONCE, TAG, out + HEAD + NONCE + length);
  return failed ? 0 : length + OVERHEAD;
}

// Returns the plaintext length, or 0 when the message is not authentic gateway traffic.
inline size_t open(const uint8_t *sealed, size_t length, uint8_t *out, size_t capacity, const uint8_t **boot) {
  if (length <= OVERHEAD || length - OVERHEAD > capacity || sealed[0] != MAGIC) return 0;
  const size_t size = length - OVERHEAD;
  uint8_t aad[7 + HEAD];
  authenticated(aad, 'G', sealed);
  if (mbedtls_gcm_auth_decrypt(&context, size, sealed + HEAD, NONCE, aad, sizeof(aad),
                               sealed + length - TAG, TAG, sealed + HEAD + NONCE, out)) return 0;
  *boot = sealed + 1;
  return size;
}
}  // namespace secure
