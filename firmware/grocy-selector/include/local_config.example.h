#pragma once
// Copy this file to local_config.h (ignored by Git). Do NOT commit real values.
// Default/offline hardware test is always the first step.
#define SELECTOR_OLED_ADDRESS 0x3C
#define SELECTOR_NETWORK_ENABLED 0
// Optional: enable network only after successful standalone testing.
// Keep HTTP disabled for a verified HTTPS deployment.
#define SELECTOR_ALLOW_HTTP 0
#define SELECTOR_WIFI_SSID ""
#define SELECTOR_WIFI_PASSWORD ""
#define SELECTOR_BASE_URL ""
#define SELECTOR_DEVICE_ID ""
#define SELECTOR_TOKEN ""
// Trust anchor (CA PEM for the actual server, not a certificate fetched blindly).
#define SELECTOR_CA_PEM ""
// Required for verified HTTPS if the RTC has not been set.
#define SELECTOR_NTP_HOST ""
