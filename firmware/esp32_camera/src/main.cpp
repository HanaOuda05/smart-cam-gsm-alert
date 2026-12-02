/*
 * Smart Camera GSM Alert - ESP32-CAM camera node firmware
 * Board: AI-Thinker ESP32-CAM (OV2640), Arduino framework, PlatformIO espressif32@6.12.0
 *
 * Endpoints
 *   http://<ip>/           test page (snapshot, start/stop stream, status)
 *   http://<ip>/capture    one JPEG frame
 *   http://<ip>/status     JSON health: Wi-Fi, heap, frames, disconnect count, reset reason
 *   http://<ip>:81/stream  MJPEG stream, read by the backend's MjpegSource (app/sources.py)
 *
 * The stream port serves ONE client at a time. In normal operation that client is
 * the backend; people watch through the dashboard (http://<pc>:8000), not the camera.
 *
 * No AI runs here. The camera only captures and serves frames; YOLO runs in the backend.
 */
#include <Arduino.h>
#include <WiFi.h>
#include "esp_camera.h"
#include "esp_http_server.h"
#include "esp_system.h"

#if __has_include("secrets.h")
#include "secrets.h"
#else
#error "Missing include/secrets.h - copy include/secrets.example.h to include/secrets.h and fill in your Wi-Fi"
#endif

// ---------------------------------------------------------------------------
// Configuration (CAMERA_NAME and CAM_STATIC_IP come from platformio.ini)
// ---------------------------------------------------------------------------
#ifndef CAMERA_NAME
#define CAMERA_NAME "CAM-1"
#endif
#ifndef CAM_STATIC_IP
#define CAM_STATIC_IP ""  // empty = DHCP
#endif
#ifndef NET_GATEWAY
#define NET_GATEWAY "192.168.1.1"
#endif
#ifndef NET_SUBNET
#define NET_SUBNET "255.255.255.0"
#endif
#ifndef NET_DNS
#define NET_DNS "8.8.8.8"
#endif

#define FIRMWARE_VERSION "0.1.0"

static const uint32_t WIFI_CONNECT_TIMEOUT_MS = 20000;   // first connection attempt at boot
static const uint32_t WIFI_RETRY_INTERVAL_MS  = 30000;   // nudge the driver while offline
static const uint32_t WIFI_RESTART_AFTER_MS   = 300000;  // reboot after 5 min offline
static const uint32_t HEARTBEAT_INTERVAL_MS   = 30000;   // serial status line

// ---------------------------------------------------------------------------
// AI-Thinker ESP32-CAM pin map
// ---------------------------------------------------------------------------
#define PWDN_GPIO_NUM     32
#define RESET_GPIO_NUM    -1
#define XCLK_GPIO_NUM      0
#define SIOD_GPIO_NUM     26
#define SIOC_GPIO_NUM     27

#define Y9_GPIO_NUM       35
#define Y8_GPIO_NUM       34
#define Y7_GPIO_NUM       39
#define Y6_GPIO_NUM       36
#define Y5_GPIO_NUM       21
#define Y4_GPIO_NUM       19
#define Y3_GPIO_NUM       18
#define Y2_GPIO_NUM        5

#define VSYNC_GPIO_NUM    25
#define HREF_GPIO_NUM     23
#define PCLK_GPIO_NUM     22

#define STATUS_LED_PIN    33  // small red LED on the back, active LOW
#define FLASH_LED_PIN      4  // bright white LED, kept off

// ---------------------------------------------------------------------------
// MJPEG framing (same format as Espressif's CameraWebServer example, known to work with OpenCV)
// ---------------------------------------------------------------------------
#define PART_BOUNDARY "123456789000000000000987654321"
static const char *STREAM_CONTENT_TYPE = "multipart/x-mixed-replace;boundary=" PART_BOUNDARY;
static const char *STREAM_BOUNDARY = "\r\n--" PART_BOUNDARY "\r\n";
static const char *STREAM_PART = "Content-Type: image/jpeg\r\nContent-Length: %u\r\nX-Timestamp: %d.%06d\r\n\r\n";

// ---------------------------------------------------------------------------
// State
// ---------------------------------------------------------------------------
static httpd_handle_t webServer = nullptr;
static httpd_handle_t streamServer = nullptr;
static char hostname[32];
static uint16_t sensorPid = 0;
static esp_reset_reason_t bootResetReason = ESP_RST_UNKNOWN;

static volatile bool wifiEverConnected = false;
static volatile bool wifiLinkUp = false;          // true between GOT_IP and the next disconnect
static volatile bool gotIpEvent = false;
static volatile bool disconnectEvent = false;
static volatile uint8_t lastDisconnectReason = 0;
static volatile uint32_t wifiDisconnects = 0;

static volatile uint32_t framesServed = 0;
static volatile uint32_t captureFailures = 0;
static volatile uint8_t streamClients = 0;

static uint32_t offlineSinceMs = 0;
static uint32_t lastRetryMs = 0;
static uint32_t lastHeartbeatMs = 0;

// ---------------------------------------------------------------------------
// Small helpers
// ---------------------------------------------------------------------------
static const char *resetReasonName(esp_reset_reason_t reason) {
  switch (reason) {
    case ESP_RST_POWERON:  return "power-on";
    case ESP_RST_SW:       return "software";
    case ESP_RST_PANIC:    return "panic";
    case ESP_RST_INT_WDT:  return "interrupt-watchdog";
    case ESP_RST_TASK_WDT: return "task-watchdog";
    case ESP_RST_WDT:      return "watchdog";
    case ESP_RST_BROWNOUT: return "brownout";
    case ESP_RST_EXT:      return "external-pin";
    case ESP_RST_DEEPSLEEP:return "deep-sleep";
    default:               return "unknown";
  }
}

static const char *frameSizeName(int frameSize) {
  switch (frameSize) {
    case FRAMESIZE_QVGA: return "QVGA 320x240";
    case FRAMESIZE_CIF:  return "CIF 400x296";
    case FRAMESIZE_VGA:  return "VGA 640x480";
    case FRAMESIZE_SVGA: return "SVGA 800x600";
    case FRAMESIZE_XGA:  return "XGA 1024x768";
    default:             return "other";
  }
}

static const char *sensorName(uint16_t pid) {
  switch (pid) {
    case OV2640_PID: return "OV2640";
    case OV3660_PID: return "OV3660";
    case OV5640_PID: return "OV5640";
    default:         return "unknown";
  }
}

static void buildHostname() {
  // "CAM-1" -> "esp32-cam-1" (shows up in the router's client list)
  String h = String("esp32-") + CAMERA_NAME;
  h.toLowerCase();
  h.replace("_", "-");
  h.replace(" ", "-");
  strlcpy(hostname, h.c_str(), sizeof(hostname));
}

static void setStatusLed(bool on) {
  digitalWrite(STATUS_LED_PIN, on ? LOW : HIGH);  // active LOW
}

// ---------------------------------------------------------------------------
// Camera
// ---------------------------------------------------------------------------
static bool initializeCamera() {
  camera_config_t config = {};
  config.ledc_channel = LEDC_CHANNEL_0;
  config.ledc_timer = LEDC_TIMER_0;
  config.pin_d0 = Y2_GPIO_NUM;
  config.pin_d1 = Y3_GPIO_NUM;
  config.pin_d2 = Y4_GPIO_NUM;
  config.pin_d3 = Y5_GPIO_NUM;
  config.pin_d4 = Y6_GPIO_NUM;
  config.pin_d5 = Y7_GPIO_NUM;
  config.pin_d6 = Y8_GPIO_NUM;
  config.pin_d7 = Y9_GPIO_NUM;
  config.pin_xclk = XCLK_GPIO_NUM;
  config.pin_pclk = PCLK_GPIO_NUM;
  config.pin_vsync = VSYNC_GPIO_NUM;
  config.pin_href = HREF_GPIO_NUM;
  config.pin_sccb_sda = SIOD_GPIO_NUM;
  config.pin_sccb_scl = SIOC_GPIO_NUM;
  config.pin_pwdn = PWDN_GPIO_NUM;
  config.pin_reset = RESET_GPIO_NUM;
  config.xclk_freq_hz = 20000000;
  config.pixel_format = PIXFORMAT_JPEG;

  if (psramFound()) {
    // VGA matches YOLO's 640 input well and is light enough for 2.4 GHz Wi-Fi.
    config.frame_size = FRAMESIZE_VGA;
    config.jpeg_quality = 12;            // 0-63, lower = better quality, bigger frames
    config.fb_count = 2;
    config.fb_location = CAMERA_FB_IN_PSRAM;
    config.grab_mode = CAMERA_GRAB_LATEST;  // always serve the newest frame, never a stale one
  } else {
    config.frame_size = FRAMESIZE_QVGA;
    config.jpeg_quality = 12;
    config.fb_count = 1;
    config.fb_location = CAMERA_FB_IN_DRAM;
    config.grab_mode = CAMERA_GRAB_WHEN_EMPTY;
  }

  esp_err_t err = esp_camera_init(&config);
  if (err != ESP_OK) {
    Serial.printf("[CAMERA] Initialization FAILED, error 0x%x\n", (unsigned)err);
    Serial.println("[CAMERA] Check: ribbon cable seated and latched, board is AI-Thinker, 5V supply is solid");
    return false;
  }

  sensor_t *sensor = esp_camera_sensor_get();
  if (sensor != nullptr) {
    sensorPid = sensor->id.PID;
    if (sensorPid == OV3660_PID) {  // OV3660 modules come flipped and dark
      sensor->set_vflip(sensor, 1);
      sensor->set_brightness(sensor, 1);
      sensor->set_saturation(sensor, -2);
    }
  }

  Serial.printf("[CAMERA] Initialization successful: sensor %s (PID 0x%02X), %s, PSRAM %s\n",
                sensorName(sensorPid), (unsigned)sensorPid, frameSizeName(config.frame_size),
                psramFound() ? "yes" : "NO");
  return true;
}

// ---------------------------------------------------------------------------
// Wi-Fi
// ---------------------------------------------------------------------------
static void onWiFiEvent(WiFiEvent_t event, WiFiEventInfo_t info) {
  switch (event) {
    case ARDUINO_EVENT_WIFI_STA_GOT_IP:
      wifiEverConnected = true;
      wifiLinkUp = true;
      gotIpEvent = true;
      break;
    case ARDUINO_EVENT_WIFI_STA_DISCONNECTED:
      lastDisconnectReason = info.wifi_sta_disconnected.reason;
      if (wifiLinkUp) {  // count real link losses only, not failed retries while offline
        wifiDisconnects++;
        wifiLinkUp = false;
      }
      disconnectEvent = true;
      break;
    default:
      break;
  }
}

static void printDisconnectHint(uint8_t reason) {
  switch (reason) {
    case WIFI_REASON_NO_AP_FOUND:
      Serial.println("[WIFI] Hint: network not found. Check the SSID and that it is 2.4 GHz.");
      break;
    case WIFI_REASON_AUTH_FAIL:
    case WIFI_REASON_4WAY_HANDSHAKE_TIMEOUT:
    case WIFI_REASON_HANDSHAKE_TIMEOUT:
      Serial.println("[WIFI] Hint: authentication failed. Check the password.");
      break;
    default:
      break;
  }
}

static bool connectWiFi(uint32_t timeoutMs) {
  WiFi.setHostname(hostname);
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);          // modem sleep adds large stream latency
  WiFi.setAutoReconnect(true);

  const char *staticIp = CAM_STATIC_IP;
  if (strlen(staticIp) > 0) {
    IPAddress ip, gateway, subnet, dns;
    if (ip.fromString(staticIp) && gateway.fromString(NET_GATEWAY) &&
        subnet.fromString(NET_SUBNET) && dns.fromString(NET_DNS)) {
      WiFi.config(ip, gateway, subnet, dns);
      Serial.printf("[WIFI] Using static IP %s\n", staticIp);
    } else {
      Serial.println("[WIFI] Static IP settings are invalid, falling back to DHCP");
    }
  }

  Serial.printf("[WIFI] Connecting to \"%s\"", WIFI_SSID);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);

  uint32_t start = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - start < timeoutMs) {
    setStatusLed((millis() / 250) % 2);  // fast blink while connecting
    Serial.print(".");
    delay(250);
  }
  Serial.println();

  if (WiFi.status() == WL_CONNECTED) {
    setStatusLed(true);
    Serial.println("[WIFI] Connected");
    return true;
  }

  Serial.printf("[WIFI] Not connected after %lu s (last reason %u). Will keep retrying in the background.\n",
                (unsigned long)(timeoutMs / 1000), (unsigned)lastDisconnectReason);
  printDisconnectHint(lastDisconnectReason);
  return false;
}

// ---------------------------------------------------------------------------
// HTTP handlers
// ---------------------------------------------------------------------------
static const char INDEX_HTML[] = R"HTML(<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>ESP32-CAM</title>
<style>
body{font-family:system-ui,sans-serif;margin:24px;background:#111;color:#eee}
button{margin:0 8px 8px 0;padding:6px 12px}a{color:#8cf;margin-right:12px}
img{max-width:100%;border:1px solid #444;margin-top:8px;min-height:40px}
pre{background:#222;padding:8px;overflow:auto}.note{color:#fb4}
</style></head><body>
<h2 id="title">ESP32-CAM</h2>
<p><button onclick="snap()">Snapshot</button><button onclick="live()">Start stream</button><button onclick="stopLive()">Stop stream</button>
<a href="/status">/status</a><a href="/capture">/capture</a></p>
<p class="note">The stream serves one viewer at a time. Stop it here before the backend connects.</p>
<img id="view" alt="">
<pre id="status">loading status...</pre>
<script>
const view = document.getElementById('view');
function snap(){ view.src = '/capture?t=' + Date.now(); }
function live(){ view.src = 'http://' + location.hostname + ':81/stream'; }
function stopLive(){ view.src = 'data:,'; }
fetch('/status').then(r => r.json()).then(j => {
  document.getElementById('title').textContent = j.name;
  document.getElementById('status').textContent = JSON.stringify(j, null, 2);
}).catch(e => { document.getElementById('status').textContent = 'status failed: ' + e; });
</script></body></html>)HTML";

static esp_err_t indexHandler(httpd_req_t *req) {
  httpd_resp_set_type(req, "text/html");
  return httpd_resp_send(req, INDEX_HTML, HTTPD_RESP_USE_STRLEN);
}

static esp_err_t captureHandler(httpd_req_t *req) {
  camera_fb_t *fb = esp_camera_fb_get();
  if (fb == nullptr) {
    captureFailures++;
    Serial.println("[CAMERA] Capture failed");
    httpd_resp_send_500(req);
    return ESP_FAIL;
  }
  httpd_resp_set_type(req, "image/jpeg");
  httpd_resp_set_hdr(req, "Content-Disposition", "inline; filename=capture.jpg");
  httpd_resp_set_hdr(req, "Access-Control-Allow-Origin", "*");
  httpd_resp_set_hdr(req, "Cache-Control", "no-store");
  esp_err_t res = httpd_resp_send(req, (const char *)fb->buf, fb->len);
  esp_camera_fb_return(fb);
  return res;
}

static esp_err_t statusHandler(httpd_req_t *req) {
  sensor_t *sensor = esp_camera_sensor_get();
  int frameSize = sensor ? (int)sensor->status.framesize : -1;
  int quality = sensor ? (int)sensor->status.quality : -1;
  String ip = WiFi.localIP().toString();
  String mac = WiFi.macAddress();

  char json[768];
  snprintf(json, sizeof(json),
           "{\"name\":\"%s\",\"firmware\":\"%s\",\"hostname\":\"%s\",\"ip\":\"%s\",\"mac\":\"%s\","
           "\"wifi_connected\":%s,\"rssi\":%d,\"uptime_s\":%lu,"
           "\"free_heap\":%lu,\"psram\":%s,\"free_psram\":%lu,"
           "\"sensor\":\"%s\",\"frame_size\":\"%s\",\"jpeg_quality\":%d,"
           "\"wifi_disconnects\":%lu,\"last_disconnect_reason\":%u,"
           "\"stream_clients\":%u,\"frames_served\":%lu,\"capture_failures\":%lu,"
           "\"reset_reason\":\"%s\"}",
           CAMERA_NAME, FIRMWARE_VERSION, hostname, ip.c_str(), mac.c_str(),
           WiFi.status() == WL_CONNECTED ? "true" : "false", (int)WiFi.RSSI(),
           (unsigned long)(millis() / 1000),
           (unsigned long)ESP.getFreeHeap(), psramFound() ? "true" : "false",
           (unsigned long)ESP.getFreePsram(),
           sensorName(sensorPid), frameSizeName(frameSize), quality,
           (unsigned long)wifiDisconnects, (unsigned)lastDisconnectReason,
           (unsigned)streamClients, (unsigned long)framesServed, (unsigned long)captureFailures,
           resetReasonName(bootResetReason));

  httpd_resp_set_type(req, "application/json");
  httpd_resp_set_hdr(req, "Access-Control-Allow-Origin", "*");
  httpd_resp_set_hdr(req, "Cache-Control", "no-store");
  return httpd_resp_send(req, json, HTTPD_RESP_USE_STRLEN);
}

static esp_err_t streamHandler(httpd_req_t *req) {
  char partHeader[128];
  esp_err_t res = httpd_resp_set_type(req, STREAM_CONTENT_TYPE);
  if (res != ESP_OK) {
    return res;
  }
  httpd_resp_set_hdr(req, "Access-Control-Allow-Origin", "*");
  httpd_resp_set_hdr(req, "Cache-Control", "no-store");

  streamClients++;
  Serial.println("[STREAM] Client connected");
  uint8_t consecutiveFailures = 0;

  while (true) {
    camera_fb_t *fb = esp_camera_fb_get();
    if (fb == nullptr) {
      captureFailures++;
      if (++consecutiveFailures >= 5) {  // the sensor is not delivering: end the stream
        Serial.println("[STREAM] Camera stopped delivering frames, closing stream");
        res = ESP_FAIL;
        break;
      }
      delay(50);
      continue;
    }
    consecutiveFailures = 0;

    res = httpd_resp_send_chunk(req, STREAM_BOUNDARY, strlen(STREAM_BOUNDARY));
    if (res == ESP_OK) {
      int headerLength = snprintf(partHeader, sizeof(partHeader), STREAM_PART, (unsigned)fb->len,
                                  (int)fb->timestamp.tv_sec, (int)fb->timestamp.tv_usec);
      res = httpd_resp_send_chunk(req, partHeader, headerLength);
    }
    if (res == ESP_OK) {
      res = httpd_resp_send_chunk(req, (const char *)fb->buf, fb->len);
    }
    esp_camera_fb_return(fb);

    if (res != ESP_OK) {  // client went away (normal when the backend restarts)
      break;
    }
    framesServed++;
  }

  streamClients--;
  Serial.println("[STREAM] Client disconnected");
  return res;
}

static void registerHandler(httpd_handle_t server, const char *uri, esp_err_t (*handler)(httpd_req_t *)) {
  httpd_uri_t route = {};
  route.uri = uri;
  route.method = HTTP_GET;
  route.handler = handler;
  route.user_ctx = nullptr;
  httpd_register_uri_handler(server, &route);
}

static bool startCameraServers() {
  httpd_config_t config = HTTPD_DEFAULT_CONFIG();
  config.max_uri_handlers = 8;
  config.send_wait_timeout = 5;   // seconds; a vanished client frees the socket quickly
  config.recv_wait_timeout = 5;
  config.lru_purge_enable = true;

  config.server_port = 80;
  config.ctrl_port = 32768;
  if (httpd_start(&webServer, &config) != ESP_OK) {
    Serial.println("[SERVER] Web server FAILED to start");
    return false;
  }
  registerHandler(webServer, "/", indexHandler);
  registerHandler(webServer, "/capture", captureHandler);
  registerHandler(webServer, "/status", statusHandler);
  Serial.println("[SERVER] Web server started on port 80");

  config.server_port = 81;
  config.ctrl_port = 32769;
  if (httpd_start(&streamServer, &config) != ESP_OK) {
    Serial.println("[SERVER] Stream server FAILED to start");
    return false;
  }
  registerHandler(streamServer, "/stream", streamHandler);
  Serial.println("[SERVER] Stream server started on port 81");
  return true;
}

static void printCameraInformation() {
  String ip = WiFi.localIP().toString();
  Serial.println("------------------------------------------------------------");
  Serial.printf("[WIFI] IP Address: %s   RSSI: %d dBm   Hostname: %s\n", ip.c_str(), (int)WiFi.RSSI(), hostname);
  Serial.printf("[INFO] %s ready\n", CAMERA_NAME);
  Serial.printf("[INFO] Test page : http://%s/\n", ip.c_str());
  Serial.printf("[INFO] Snapshot  : http://%s/capture\n", ip.c_str());
  Serial.printf("[INFO] Status    : http://%s/status\n", ip.c_str());
  Serial.printf("[INFO] Stream    : http://%s:81/stream   <- use this as the backend source\n", ip.c_str());
  Serial.println("------------------------------------------------------------");
}

// ---------------------------------------------------------------------------
// Arduino entry points
// ---------------------------------------------------------------------------
void setup() {
  Serial.begin(115200);
  Serial.setDebugOutput(false);
  delay(300);

  pinMode(STATUS_LED_PIN, OUTPUT);
  setStatusLed(false);
  pinMode(FLASH_LED_PIN, OUTPUT);
  digitalWrite(FLASH_LED_PIN, LOW);

  bootResetReason = esp_reset_reason();
  buildHostname();

  Serial.println();
  Serial.printf("[BOOT] %s firmware %s, reset reason: %s\n", CAMERA_NAME, FIRMWARE_VERSION,
                resetReasonName(bootResetReason));
  if (bootResetReason == ESP_RST_BROWNOUT) {
    Serial.println("[POWER] The last reset was a BROWNOUT: the 5V supply sagged. Use a stronger supply.");
  }

  if (!initializeCamera()) {
    Serial.println("[BOOT] Restarting in 5 s...");
    delay(5000);
    ESP.restart();
  }

  WiFi.onEvent(onWiFiEvent);
  connectWiFi(WIFI_CONNECT_TIMEOUT_MS);

  if (!startCameraServers()) {
    Serial.println("[BOOT] Restarting in 5 s...");
    delay(5000);
    ESP.restart();
  }

  if (WiFi.status() == WL_CONNECTED) {
    printCameraInformation();
  }
  gotIpEvent = false;  // already printed above
  lastHeartbeatMs = millis();
}

void loop() {
  uint32_t now = millis();
  bool online = WiFi.status() == WL_CONNECTED;

  if (gotIpEvent) {
    gotIpEvent = false;
    Serial.println("[WIFI] Connected");
    printCameraInformation();
  }
  if (disconnectEvent) {
    disconnectEvent = false;
    if (!online) {
      Serial.printf("[WIFI] Disconnected (reason %u, total disconnects %lu)\n",
                    (unsigned)lastDisconnectReason, (unsigned long)wifiDisconnects);
      printDisconnectHint(lastDisconnectReason);
    }
  }

  if (online) {
    offlineSinceMs = 0;
    setStatusLed(true);  // solid red = on the network
  } else {
    if (offlineSinceMs == 0) {
      offlineSinceMs = now;
      lastRetryMs = now;
    }
    setStatusLed((now / 500) % 2);  // slow blink = offline

    if (now - lastRetryMs >= WIFI_RETRY_INTERVAL_MS) {
      lastRetryMs = now;
      Serial.printf("[WIFI] Still offline after %lu s, retrying\n", (unsigned long)((now - offlineSinceMs) / 1000));
      WiFi.disconnect();
      WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
    }
    if (now - offlineSinceMs >= WIFI_RESTART_AFTER_MS) {
      Serial.println("[WIFI] Offline for 5 minutes, restarting");
      delay(200);
      ESP.restart();
    }
  }

  if (now - lastHeartbeatMs >= HEARTBEAT_INTERVAL_MS) {
    lastHeartbeatMs = now;
    Serial.printf("[STATUS] wifi=%s rssi=%d heap=%lu psram=%lu stream_clients=%u frames=%lu fails=%lu\n",
                  online ? "up" : "down", online ? (int)WiFi.RSSI() : 0,
                  (unsigned long)ESP.getFreeHeap(), (unsigned long)ESP.getFreePsram(),
                  (unsigned)streamClients, (unsigned long)framesServed, (unsigned long)captureFailures);
  }

  delay(100);
}
