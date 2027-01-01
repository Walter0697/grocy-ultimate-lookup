#pragma once

#if defined(SELECTOR_CI_NETWORK_COMPILE)
// Deliberately nonempty but unusable fixture values so the CI linker includes
// the full network path. This target is never uploaded as a hardware artifact.
#define SELECTOR_NETWORK_ENABLED 1
#define SELECTOR_WIFI_SSID "compile-only-nonexistent"
#define SELECTOR_WIFI_PASSWORD "compile-only"
#define SELECTOR_BASE_URL "https://example.invalid"
#define SELECTOR_DEVICE_ID "compile-only-selector"
#define SELECTOR_TOKEN "compile-only-token"
#define SELECTOR_CA_PEM "compile-only-invalid-cert"
#define SELECTOR_NTP_HOST "example.invalid"
#elif __has_include("local_config.h")
#include "local_config.h"
#endif
#ifndef SELECTOR_OLED_ADDRESS
#define SELECTOR_OLED_ADDRESS 0x3C
#endif
#ifndef SELECTOR_NETWORK_ENABLED
#define SELECTOR_NETWORK_ENABLED 0
#endif
#ifndef SELECTOR_ALLOW_HTTP
#define SELECTOR_ALLOW_HTTP 0
#endif
#ifndef SELECTOR_WIFI_SSID
#define SELECTOR_WIFI_SSID ""
#endif
#ifndef SELECTOR_WIFI_PASSWORD
#define SELECTOR_WIFI_PASSWORD ""
#endif
#ifndef SELECTOR_BASE_URL
#define SELECTOR_BASE_URL ""
#endif
#ifndef SELECTOR_DEVICE_ID
#define SELECTOR_DEVICE_ID ""
#endif
#ifndef SELECTOR_TOKEN
#define SELECTOR_TOKEN ""
#endif
#ifndef SELECTOR_CA_PEM
#define SELECTOR_CA_PEM ""
#endif
#ifndef SELECTOR_NTP_HOST
#define SELECTOR_NTP_HOST ""
#endif

namespace hw {
constexpr int sda = 8, scl = 9;
constexpr int prev = 4, next = 5, ok = 6;
constexpr int width = 128, height = 32;
constexpr int oledAddress = SELECTOR_OLED_ADDRESS;
static_assert(oledAddress == 0x3C || oledAddress == 0x3D,
              "Confirm the display and use its 7-bit 0x3C or 0x3D address");
}
