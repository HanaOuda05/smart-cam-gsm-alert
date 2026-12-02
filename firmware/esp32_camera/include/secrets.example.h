// Copy this file to include/secrets.h and fill in your values.
// secrets.h is git-ignored: the repository is public, never commit the real file.
#pragma once

// 2.4 GHz network only. The ESP32 cannot see 5 GHz networks.
#define WIFI_SSID     "YOUR_WIFI_NAME"
#define WIFI_PASSWORD "YOUR_WIFI_PASSWORD"

// Used only when CAM_STATIC_IP is set in platformio.ini.
#define NET_GATEWAY "192.168.1.1"
#define NET_SUBNET  "255.255.255.0"
#define NET_DNS     "8.8.8.8"
