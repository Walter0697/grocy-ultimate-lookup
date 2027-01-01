#include <Arduino.h>
#include <Wire.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>
#include <ArduinoJson.h>
#include <HTTPClient.h>
#include <WiFi.h>
#include <WiFiClientSecure.h>
#include <time.h>
#include <vector>

#include "config.h"
#include "selector_logic.h"

namespace {
constexpr uint32_t pollInterval = 2000;
constexpr uint32_t reconnectInterval = 15000;
constexpr uint32_t catalogInterval = 60000;
constexpr size_t maxBody = 16384;
constexpr size_t maxLocations = 64;

Adafruit_SSD1306 display(hw::width, hw::height, &Wire, -1);
bool oledReady = false;
selector::Button previous, next, confirm;
selector::Selection selection;
struct Location { int id; String name; };
std::vector<Location> locations;
String baseUrl, boundScanner, lastScreen, benchEvent = "Press a button";
String fault = "Not synced";
bool networkActive = false, connected = false, clockStarted = false, secure = false;
bool catalogLoaded = false, havePolled = false;
uint32_t lastPoll = 0, lastCatalog = 0, lastReconnect = 0;
int benchIndex = 1;

String printable(const String& input, size_t max = 21) {
    String output;
    for (size_t i = 0; i < input.length() && output.length() < max; ++i) {
        const uint8_t ch = input[i];
        if (ch >= 32 && ch <= 126) output += char(ch);
        else if ((ch & 0xC0) != 0x80) output += '?'; // simple ASCII OLED font
    }
    return output;
}

void screen(String one, String two, String three, String four) {
    String joined = one + "\n" + two + "\n" + three + "\n" + four;
    if (joined == lastScreen) return;
    lastScreen = joined;
    if (!oledReady) return;
    display.clearDisplay();
    display.setTextSize(1);
    display.setTextColor(SSD1306_WHITE);
    display.setTextWrap(false);
    display.setCursor(0, 0); display.print(printable(one));
    display.setCursor(0, 8); display.print(printable(two));
    display.setCursor(0, 16); display.print(printable(three));
    display.setCursor(0, 24); display.print(printable(four));
    display.display();
}

void startDisplay() {
    Wire.begin(hw::sda, hw::scl, 100000);
    Wire.setTimeOut(50);
    Serial.println("I2C scan (GPIO8 SDA / GPIO9 SCL):");
    bool expected = false;
    for (uint8_t address = 0x08; address <= 0x77; ++address) {
        Wire.beginTransmission(address);
        if (Wire.endTransmission() == 0) {
            Serial.printf("  ACK 0x%02X\n", address);
            if (address == hw::oledAddress) expected = true;
        }
    }
    if (!expected) {
        Serial.println("Expected OLED address absent. Check 3.3V/GND, SDA/SCL, pullups and configured address.");
        return;
    }
    // ACK alone does not identify the controller. SSD1306, 128x32 is an assumption.
    // periphBegin=false prevents the library changing our explicit I2C pins.
    oledReady = display.begin(SSD1306_SWITCHCAPVCC, hw::oledAddress, false, false);
    Serial.println(oledReady ? "SSD1306 driver started (visual check required)" : "OLED allocation/init failed");
}

bool localConfigValid() {
    baseUrl = SELECTOR_BASE_URL;
    while (baseUrl.endsWith("/")) baseUrl.remove(baseUrl.length() - 1);
    secure = baseUrl.startsWith("https://");
    if (!secure && (!SELECTOR_ALLOW_HTTP || !baseUrl.startsWith("http://"))) return false;
    if (baseUrl.indexOf('@') >= 0 || baseUrl.indexOf('?') >= 0 || baseUrl.indexOf('#') >= 0) return false;
    for (size_t i = 0; i < baseUrl.length(); ++i) {
        if (uint8_t(baseUrl[i]) <= 32 || uint8_t(baseUrl[i]) == 127) return false;
    }
    if (baseUrl.length() <= (secure ? 8U : 7U)) return false;
    String id = SELECTOR_DEVICE_ID, token = SELECTOR_TOKEN;
    if (!id.length() || id.length() > 120 || !token.length() || token.length() > 512 ||
        !strlen(SELECTOR_WIFI_SSID)) return false;
    for (size_t i = 0; i < id.length(); ++i) {
        char c = id[i];
        if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
            (c >= '0' && c <= '9') || c == '-' || c == '_' || c == '.')) return false;
    }
    if (id == "." || id == "..") return false;
    for (size_t i = 0; i < token.length(); ++i) {
        if (uint8_t(token[i]) <= 32 || uint8_t(token[i]) == 127) return false;
    }
    return !secure || (strlen(SELECTOR_CA_PEM) && strlen(SELECTOR_NTP_HOST));
}

class BoundedBody : public Stream {
public:
    String text;
    bool overflow = false;
    int available() override { return 0; }
    int read() override { return -1; }
    int peek() override { return -1; }
    void flush() override {}
    size_t write(uint8_t byte) override { return write(&byte, 1); }
    size_t write(const uint8_t* data, size_t size) override {
        if (size > maxBody - text.length() || !text.concat(reinterpret_cast<const char*>(data), size)) {
            overflow = true;
            return 0;
        }
        return size;
    }
};

bool timeReady() { return !secure || time(nullptr) > 1700000000; }

String selectorPath() {
    return String("/scanner/location/selectors/") + SELECTOR_DEVICE_ID;
}

// No redirects: an external location service must not forward the selector token.
// Explicit verified CA for HTTPS. Insecure TLS is never used.
bool requestJson(const String& path, const String* payload, DynamicJsonDocument& result) {
    if (WiFi.status() != WL_CONNECTED || !timeReady()) {
        fault = "Not synced";
        return false;
    }
    WiFiClient local;
    WiFiClientSecure tls;
    if (secure) {
        tls.setCACert(SELECTOR_CA_PEM);
        tls.setHandshakeTimeout(4);
    }
    WiFiClient& transport = secure ? static_cast<WiFiClient&>(tls) : local;
    HTTPClient http;
    http.setConnectTimeout(2500);
    http.setTimeout(3000);
    http.setFollowRedirects(HTTPC_DISABLE_FOLLOW_REDIRECTS);
    if (!http.begin(transport, baseUrl + path)) {
        fault = "Not synced: connect";
        return false;
    }
    http.addHeader("X-Selector-Token", SELECTOR_TOKEN);
    http.addHeader("Accept", "application/json");
    int code;
    if (payload) {
        http.addHeader("Content-Type", "application/json");
        code = http.POST(*payload);
    } else {
        code = http.GET();
    }
    if (code != 200) {
        if (code == 401 || code == 403) fault = "Not synced: auth";
        else if (code == 409) fault = "Not synced: changed";
        else if (code == 404) fault = "Not synced: missing";
        else fault = "Not synced";
        http.end();
        return false;
    }
    BoundedBody body;
    const int length = http.getSize();
    const bool ok = length <= int(maxBody) && http.writeToStream(&body) >= 0 &&
        !body.overflow && body.text.length() <= maxBody;
    http.end();
    if (!ok || deserializeJson(result, body.text)) {
        fault = "Not synced: response";
        return false;
    }
    return true;
}

bool parseSnapshot(JsonVariantConst doc, selector::Snapshot& state) {
    if (!doc.is<JsonObjectConst>() || !doc["scanner_id"].is<const char*>() ||
        !doc["revision"].is<uint64_t>() || !doc["status"].is<const char*>()) return false;
    state.revision = doc["revision"].as<uint64_t>();
    if (!doc["location_id"].isNull()) {
        if (!doc["location_id"].is<int>() || doc["location_id"].as<int>() <= 0) return false;
        state.location = doc["location_id"].as<int>();
    }
    if (!doc["acknowledged_revision"].isNull()) {
        if (!doc["acknowledged_revision"].is<uint64_t>()) return false;
        state.acknowledged = doc["acknowledged_revision"].as<uint64_t>();
    }
    String status = doc["status"].as<const char*>();
    if (status == "unselected") {
        if (state.location != 0 || state.revision != 0 || state.acknowledged != 0) return false;
    } else {
        if (status != "pending" && status != "ready") return false;
        if (state.location <= 0 || state.revision == 0 ||
            !doc["location_name"].is<const char*>()) return false;
        if (state.acknowledged && state.acknowledged != state.revision) return false;
        state.ready = status == "ready";
        if (state.ready && state.acknowledged != state.revision) return false;
    }
    String scanner = doc["scanner_id"].as<const char*>();
    if (!scanner.length() || scanner.length() > 120) return false;
    if (!boundScanner.length()) boundScanner = scanner;
    if (boundScanner != scanner) {
        fault = "Not synced: remap";
        return false; // reboot deliberately after changing the server binding
    }
    return true;
}

int locationIndex(int id) {
    for (size_t index = 0; index < locations.size(); ++index) {
        if (locations[index].id == id) return int(index);
    }
    return -1;
}

void renderNetwork(bool checking = false) {
    int idx = locationIndex(selection.highlighted());
    String name = idx < 0 ? "No location selected" : locations[idx].name;
    String detail = idx < 0 ? "Choose with PREV/NEXT" :
        String("ID ") + locations[idx].id + " [" + (idx + 1) + "/" + locations.size() + "]";
    // A highlighted shelf has no authority until tracked and acked. Never leave
    // Ready on screen while a new HTTP poll/POST is blocking.
    String status = "Not synced";
    if (checking) status = "Checking sync...";
    else if (WiFi.status() != WL_CONNECTED) status = "Not synced: WiFi";
    else if (!timeReady()) status = "Not synced: clock";
    else if (idx >= 0 && selection.ready(millis())) status = "Ready";
    else if (!selection.fresh(millis())) status = fault;
    else if (selection.needsConfirm()) status = "Not synced: confirm";
    else if (selection.awaiting()) status = "Waiting for Pi";
    screen("Grocy location", name, detail, status);
}

bool loadCatalog() {
    DynamicJsonDocument doc(maxBody);
    if (!requestJson(selectorPath() + "/locations", nullptr, doc) || !doc.is<JsonArray>()) {
        catalogLoaded = false;
        return false;
    }
    std::vector<Location> received;
    for (JsonVariantConst row : doc.as<JsonArrayConst>()) {
        if (received.size() >= maxLocations || !row["id"].is<int>() ||
            row["id"].as<int>() <= 0 || !row["name"].is<const char*>()) {
            fault = "Not synced: catalog";
            catalogLoaded = false;
            return false;
        }
        int id = row["id"].as<int>();
        String name = row["name"].as<const char*>();
        if (!name.length() || name.length() > 200) {
            fault = "Not synced: catalog";
            catalogLoaded = false;
            return false;
        }
        for (const auto& item : received) {
            if (item.id == id) {
                fault = "Not synced: catalog";
                catalogLoaded = false;
                return false;
            }
        }
        received.push_back({id, name});
    }
    locations.swap(received);
    catalogLoaded = true;
    lastCatalog = millis();
    return true;
}

void pollSelection() {
    renderNetwork(true);
    if (!catalogLoaded || uint32_t(millis() - lastCatalog) >= catalogInterval) {
        if (!loadCatalog()) {
            selection.invalidate();
            renderNetwork();
            return;
        }
    }
    DynamicJsonDocument doc(maxBody);
    selector::Snapshot state;
    if (!requestJson(selectorPath(), nullptr, doc) || !parseSnapshot(doc.as<JsonVariantConst>(), state)) {
        selection.invalidate();
        renderNetwork();
        return;
    }
    selection.observe(state, millis());
    if (locationIndex(selection.highlighted()) < 0 && !locations.empty()) {
        selection.browse(locations.front().id); // never commits automatically
    }
    fault = "Not synced";
    renderNetwork();
}

void navigate(int delta) {
    if (locations.empty()) return;
    int index = locationIndex(selection.highlighted());
    if (index < 0) index = delta > 0 ? 0 : int(locations.size()) - 1;
    else index = (index + delta + int(locations.size())) % int(locations.size());
    selection.browse(locations[index].id);
}

void confirmSelection() {
    // Never submit blind: electrical ACK is not proof of the OLED controller,
    // but absence means the operator cannot reliably see the pending state.
    Wire.beginTransmission(hw::oledAddress);
    const bool displayResponded = Wire.endTransmission() == 0;
    if (!oledReady || !displayResponded) {
        oledReady = false;
        selection.invalidate();
        fault = "Not synced: OLED";
        Serial.println("OLED unavailable; location not submitted. Power off and check display.");
        return;
    }
    // Only a deliberate debounced release starts one POST; no auto retry.
    if (WiFi.status() != WL_CONNECTED || !timeReady() || !catalogLoaded ||
        locationIndex(selection.highlighted()) < 0) {
        selection.invalidate();
        fault = "Not synced";
        return;
    }
    selector::Choice choice = selection.beginConfirm(millis());
    if (!choice.location) return;
    renderNetwork(true);
    StaticJsonDocument<512> request;
    request["selector_id"] = SELECTOR_DEVICE_ID;
    request["location_id"] = choice.location;
    request["expected_revision"] = choice.expectedRevision;
    String body;
    serializeJson(request, body);
    DynamicJsonDocument response(maxBody);
    selector::Snapshot state;
    if (requestJson("/scanner/location", &body, response) && parseSnapshot(response.as<JsonVariantConst>(), state)) {
        selection.accepted(state, millis());
    } else {
        // Unknown outcome: next GET reconciles exact matching location/revision.
        // If absent or changed, another explicit confirmation is required.
        selection.invalidate();
    }
    havePolled = false;  // ask server status next loop
}

void benchScreen() {
    screen("Hardware TEST / OFF", String("Selection ") + benchIndex + "/3",
           "PREV NEXT OK/BACK", benchEvent);
}

void startWifi() {
    WiFi.persistent(false);
    WiFi.mode(WIFI_STA);
    WiFi.setAutoReconnect(true);
    WiFi.begin(SELECTOR_WIFI_SSID, SELECTOR_WIFI_PASSWORD);
    lastReconnect = millis();
}

bool readButton(int pin) { return digitalRead(pin) == LOW; }

void updateButtons() {
    const uint32_t now = millis();
    auto prevEvent = previous.update(readButton(hw::prev), now);
    auto nextEvent = next.update(readButton(hw::next), now);
    auto okEvent = confirm.update(readButton(hw::ok), now, 700);
    if (prevEvent == selector::ButtonEvent::Short) {
        if (networkActive) navigate(-1);
        else { benchIndex = benchIndex == 1 ? 3 : benchIndex - 1; benchEvent = "PREV pressed"; Serial.println("PREV"); }
    }
    if (nextEvent == selector::ButtonEvent::Short) {
        if (networkActive) navigate(1);
        else { benchIndex = benchIndex == 3 ? 1 : benchIndex + 1; benchEvent = "NEXT pressed"; Serial.println("NEXT"); }
    }
    if (okEvent == selector::ButtonEvent::Short) {
        if (networkActive) confirmSelection();
        else { benchEvent = "OK confirmed (test)"; Serial.println("OK short"); }
    } else if (okEvent == selector::ButtonEvent::Long) {
        if (networkActive) selection.back();
        else { benchIndex = 1; benchEvent = "BACK (test)"; Serial.println("OK long / BACK"); }
    }
}

} // namespace

void setup() {
    Serial.begin(115200);
    delay(300);
    Serial.println("Grocy selector: rev7 hardware pin map");
    pinMode(hw::prev, INPUT_PULLUP);
    pinMode(hw::next, INPUT_PULLUP);
    pinMode(hw::ok, INPUT_PULLUP);
    previous.begin(readButton(hw::prev), millis());
    next.begin(readButton(hw::next), millis());
    confirm.begin(readButton(hw::ok), millis());
    startDisplay();
    networkActive = SELECTOR_NETWORK_ENABLED && oledReady && localConfigValid();
    if (networkActive) {
        Serial.println(secure ? "Network selector (verified TLS)" : "WARNING: explicit unencrypted HTTP mode");
        startWifi();
        renderNetwork();
    } else {
        Serial.println(SELECTOR_NETWORK_ENABLED ? "Network config rejected or OLED unavailable; hardware test only" : "Standalone test; WiFi disabled");
        benchScreen();
    }
}

void loop() {
    updateButtons();
    if (!networkActive) {
        benchScreen();
        delay(10);
        return;
    }
    if (WiFi.status() != WL_CONNECTED) {
        selection.invalidate();
        connected = false;
        havePolled = false;
        if (uint32_t(millis() - lastReconnect) >= reconnectInterval) {
            WiFi.reconnect();
            lastReconnect = millis();
        }
    } else {
        if (!connected) {
            connected = true;
            havePolled = false;
            catalogLoaded = false;
        }
        if (secure && !clockStarted) {
            configTime(0, 0, SELECTOR_NTP_HOST);
            clockStarted = true;
        }
        if (timeReady() && (!havePolled || uint32_t(millis() - lastPoll) >= pollInterval)) {
            pollSelection();
            havePolled = true;
            lastPoll = millis();
        }
    }
    renderNetwork();
    delay(10);
}
