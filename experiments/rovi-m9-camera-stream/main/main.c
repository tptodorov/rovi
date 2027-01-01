// rovi-m9-camera-stream: bench spike. Camera on core 1 task pair, Wi-Fi STA, MJPEG over HTTP and chunked JPEG over UDP.
#include "esp_heap_caps.h"
#include <netinet/tcp.h>
#include <string.h>
#include <stdio.h>
#include <sys/socket.h>
#include <netdb.h>
#include "esp_log.h"
#include "esp_wifi.h"
#include "esp_event.h"
#include "esp_netif.h"
#include "esp_timer.h"
#include "esp_http_server.h"
#include "esp_camera.h"
#include "nvs_flash.h"
#include "mdns.h"
#include "led_strip.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/semphr.h"
#include "freertos/event_groups.h"

static const char *TAG = "cam";

// Pin map: common "ESP32-S3-WROOM CAM" (Freenove style). Verify on the board.
#define PIN_PWDN  -1
#define PIN_RESET -1
#define PIN_XCLK  15
#define PIN_SIOD   4
#define PIN_SIOC   5
#define PIN_D0 11
#define PIN_D1  9
#define PIN_D2  8
#define PIN_D3 10
#define PIN_D4 12
#define PIN_D5 18
#define PIN_D6 17
#define PIN_D7 16
#define PIN_VSYNC 6
#define PIN_HREF  7
#define PIN_PCLK 13

#ifndef STREAM_CORE
#define STREAM_CORE 0   // capture owns core 1; the sender shares core 0 with Wi-Fi and lwip
#endif
#ifndef XCLK_RUN_MHZ
#define XCLK_RUN_MHZ 24    // raised after init: the frame rate follows the clock (measured 10 MHz 5 fps, 20 MHz 11, 24 MHz 26; 27+ MHz stalls)
#endif
#ifndef XCLK_HZ
#define XCLK_HZ 20000000   // the driver sizes the sensor PLL from this at init
#endif
#define UDP_PORT 7778
#define CHUNK 1200

static volatile uint32_t g_frames, g_bytes, g_http_drops, g_udp_frames;
static EventGroupHandle_t g_wifi;

static void wifi_ev(void *a, esp_event_base_t b, int32_t id, void *d) {
    if (b == WIFI_EVENT && id == WIFI_EVENT_STA_START) esp_wifi_connect();
    else if (b == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) esp_wifi_connect();
    else if (b == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        ip_event_got_ip_t *e = d;
        ESP_LOGI(TAG, "got ip " IPSTR, IP2STR(&e->ip_info.ip));
        xEventGroupSetBits(g_wifi, 1);
    }
}

#ifdef AP_MODE
// Bench mode: the board is its own access point (192.168.4.1), like the car's fallback network. No router or bridge in the path.
static void wifi_start(void) {
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    esp_netif_create_default_wifi_ap();
    wifi_init_config_t c = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&c));
    wifi_config_t w = {0};
    strlcpy((char *)w.ap.ssid, "rovi-cam-bench", sizeof w.ap.ssid);
    strlcpy((char *)w.ap.password, AP_PASS, sizeof w.ap.password);
    w.ap.ssid_len = strlen("rovi-cam-bench"); w.ap.channel = 1; w.ap.max_connection = 2; w.ap.authmode = WIFI_AUTH_WPA2_PSK;
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_AP));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_AP, &w));
    ESP_ERROR_CHECK(esp_wifi_start());
    ESP_LOGI(TAG, "AP rovi-cam-bench up, 192.168.4.1");
}
#else
static void wifi_start(void) {
    g_wifi = xEventGroupCreate();
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    esp_netif_create_default_wifi_sta();
    wifi_init_config_t c = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&c));
    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, wifi_ev, NULL));
    ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, wifi_ev, NULL));
    wifi_config_t w = {0};
    strlcpy((char *)w.sta.ssid, WIFI_SSID, sizeof w.sta.ssid);
    strlcpy((char *)w.sta.password, WIFI_PASS, sizeof w.sta.password);
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &w));
    ESP_ERROR_CHECK(esp_wifi_start());
    esp_wifi_set_ps(WIFI_PS_NONE);
    xEventGroupWaitBits(g_wifi, 1, pdFALSE, pdTRUE, portMAX_DELAY);
}
#endif

static esp_err_t cam_start(framesize_t fs, int q) {
    camera_config_t c = {
        .pin_pwdn = PIN_PWDN, .pin_reset = PIN_RESET, .pin_xclk = PIN_XCLK,
        .pin_sccb_sda = PIN_SIOD, .pin_sccb_scl = PIN_SIOC,
        .pin_d0 = PIN_D0, .pin_d1 = PIN_D1, .pin_d2 = PIN_D2, .pin_d3 = PIN_D3,
        .pin_d4 = PIN_D4, .pin_d5 = PIN_D5, .pin_d6 = PIN_D6, .pin_d7 = PIN_D7,
        .pin_vsync = PIN_VSYNC, .pin_href = PIN_HREF, .pin_pclk = PIN_PCLK,
        .xclk_freq_hz = XCLK_HZ, .ledc_timer = LEDC_TIMER_0, .ledc_channel = LEDC_CHANNEL_0,
        .pixel_format = PIXFORMAT_JPEG, .frame_size = fs, .jpeg_quality = q,
        .fb_count = 2, .fb_location = CAMERA_FB_IN_PSRAM, .grab_mode = CAMERA_GRAB_LATEST,
    };
    esp_err_t e = esp_camera_init(&c);
    if (e != ESP_OK) return e;
    sensor_t *s = esp_camera_sensor_get();
    s->set_xclk(s, LEDC_TIMER_0, XCLK_RUN_MHZ);
    s->set_vflip(s, 1); s->set_hmirror(s, 1);             // board mounted upside down: 180 degree rotation
    s->set_whitebal(s, 1); s->set_awb_gain(s, 1); s->set_wb_mode(s, 0);
    s->set_exposure_ctrl(s, 1); s->set_aec2(s, 1); s->set_ae_level(s, 0);
    s->set_gain_ctrl(s, 1); s->set_gainceiling(s, GAINCEILING_16X);
    s->set_lenc(s, 1); s->set_bpc(s, 1); s->set_wpc(s, 1); s->set_raw_gma(s, 1);
    s->set_brightness(s, 1); s->set_saturation(s, 0); s->set_contrast(s, 0);
    return ESP_OK;
}

// ---- HTTP ----
// Capture/send split: one task keeps grabbing frames into a latest-frame slot while the stream handler sends the
// previous one, so capture (~19 fps alone) is not serialised with the Wi-Fi send.
#ifndef CAP_CORE
#define CAP_CORE 1
#endif
enum { SLOT_MAX = 96 * 1024 };
static uint8_t *g_slot[2]; static size_t g_slot_len[2]; static int g_cur = -1; static volatile uint32_t g_seq;
static SemaphoreHandle_t g_mu; static volatile int g_clients; static volatile uint32_t g_cap, g_capmax_ms; static int64_t g_caplast;

static void cap_task(void *arg) {
    for (;;) {
        if (g_clients <= 0) { vTaskDelay(pdMS_TO_TICKS(50)); continue; }
        camera_fb_t *fb = esp_camera_fb_get();
        if (!fb) { vTaskDelay(1); continue; }
        { int64_t t = esp_timer_get_time(); if (g_caplast && (t - g_caplast) / 1000 > g_capmax_ms) g_capmax_ms = (t - g_caplast) / 1000; g_caplast = t; g_cap++; }
        if (fb->len <= SLOT_MAX) {
            xSemaphoreTake(g_mu, portMAX_DELAY);
            int i = (g_cur + 1) & 1;
            memcpy(g_slot[i], fb->buf, fb->len); g_slot_len[i] = fb->len; g_cur = i; g_seq++;
            xSemaphoreGive(g_mu);
        }
        esp_camera_fb_return(fb);
    }
}

static esp_err_t stream_h(httpd_req_t *r) {
    httpd_resp_set_type(r, "multipart/x-mixed-replace;boundary=frame");
    // One small write per frame part: Nagle plus delayed ACKs on a jittery link cost ~100 ms per extra write.
    int one = 1; setsockopt(httpd_req_to_sockfd(r), IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
    uint8_t *out = heap_caps_malloc(SLOT_MAX + 96, MALLOC_CAP_SPIRAM);   // header + JPEG in one chunk
    if (!out) return ESP_FAIL;
    char hdr[96]; uint32_t seen = g_seq; int idle = 0; esp_err_t e = ESP_OK;
    g_clients++;
    while (e == ESP_OK) {
        if (g_seq == seen) { vTaskDelay(1); if (++idle > 3000) break; continue; }   // ~3 s without a frame: give up
        idle = 0;
        xSemaphoreTake(g_mu, portMAX_DELAY);
        seen = g_seq; size_t len = g_slot_len[g_cur];
        int n = snprintf(hdr, sizeof hdr, "\r\n--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %u\r\n\r\n", (unsigned)len);
        memcpy(out, hdr, n); memcpy(out + n, g_slot[g_cur], len);
        xSemaphoreGive(g_mu);
        e = httpd_resp_send_chunk(r, (const char *)out, n + len);
        g_frames++; g_bytes += len;
    }
    g_clients--;
    free(out);
    return ESP_OK;
}
static esp_err_t snap_h(httpd_req_t *r) {
    camera_fb_t *fb = esp_camera_fb_get();
    if (!fb) return httpd_resp_send_500(r);
    httpd_resp_set_type(r, "image/jpeg");
    esp_err_t e = httpd_resp_send(r, (const char *)fb->buf, fb->len);
    esp_camera_fb_return(fb);
    return e;
}
// Capture-only rate: grab frames for ?ms= (default 5000) without sending them. Stop other stream clients first.
static esp_err_t bench_h(httpd_req_t *r) {
    char q[32], v[12]; int ms = 5000;
    if (httpd_req_get_url_query_str(r, q, sizeof q) == ESP_OK && httpd_query_key_value(q, "ms", v, sizeof v) == ESP_OK) ms = atoi(v);
    int64_t t0 = esp_timer_get_time(), last = t0; int n = 0, worst = 0; long bytes = 0;
    while (esp_timer_get_time() - t0 < (int64_t)ms * 1000) {
        camera_fb_t *fb = esp_camera_fb_get();
        if (!fb) continue;
        int64_t now = esp_timer_get_time(); if (n && now - last > worst) worst = (int)(now - last); last = now;
        n++; bytes += fb->len; esp_camera_fb_return(fb);
    }
    char out[96]; int len = snprintf(out, sizeof out, "frames=%d fps=%.1f worst_gap_ms=%d avg_bytes=%ld core=%d\n", n, n * 1e6 / (double)(esp_timer_get_time() - t0), worst / 1000, n ? bytes / n : 0, xPortGetCoreID());
    return httpd_resp_send(r, out, len);
}

// Link test: send ?kb= KiB (default 1024) in ?chunk= byte writes (default 13000, about one frame) as fast as the socket takes them.
static esp_err_t blob_h(httpd_req_t *r) {
    char q[48], v[12]; int kb = 1024, chunk = 13000;
    if (httpd_req_get_url_query_str(r, q, sizeof q) == ESP_OK) {
        if (httpd_query_key_value(q, "kb", v, sizeof v) == ESP_OK) kb = atoi(v);
        if (httpd_query_key_value(q, "chunk", v, sizeof v) == ESP_OK) chunk = atoi(v);
    }
    if (chunk < 1 || chunk > 65536) chunk = 13000;
    int one = 1; setsockopt(httpd_req_to_sockfd(r), IPPROTO_TCP, TCP_NODELAY, &one, sizeof one);
    uint8_t *b = calloc(1, chunk);
    for (long left = (long)kb * 1024; left > 0 && b; left -= chunk)
        if (httpd_resp_send_chunk(r, (const char *)b, left < chunk ? left : chunk) != ESP_OK) break;
    free(b);
    return httpd_resp_send_chunk(r, NULL, 0);
}

static esp_err_t status_h(httpd_req_t *r) {
    sensor_t *s = esp_camera_sensor_get();
    char b[384];
    wifi_ap_record_t ap = {0}; esp_wifi_sta_get_ap_info(&ap);
    wifi_bandwidth_t bw = 0; esp_wifi_get_bandwidth(WIFI_IF_STA, &bw);
    wifi_ps_type_t ps = 0; esp_wifi_get_ps(&ps);
    int8_t txp = 0; esp_wifi_get_max_tx_power(&txp);
    int n = snprintf(b, sizeof b, "{\"pid\":\"0x%x\",\"frames\":%u,\"bytes\":%u,\"udp_frames\":%u,\"heap\":%u,\"psram\":%u,"
        "\"rssi\":%d,\"chan\":%d,\"bw\":%d,\"ps\":%d,\"txp\":%d,\"cap\":%u,\"cap_max_ms\":%u}",
        s ? s->id.PID : 0, (unsigned)g_frames, (unsigned)g_bytes, (unsigned)g_udp_frames,
        (unsigned)esp_get_free_heap_size(), (unsigned)heap_caps_get_free_size(MALLOC_CAP_SPIRAM),
        ap.rssi, ap.primary, (int)bw, (int)ps, (int)txp, (unsigned)g_cap, (unsigned)g_capmax_ms);
    httpd_resp_set_type(r, "application/json");
    return httpd_resp_send(r, b, n);
}
// /set?fs=N&q=N  (framesize enum, quality 0-63)
static esp_err_t set_h(httpd_req_t *r) {
    char q[64], v[8];
    sensor_t *s = esp_camera_sensor_get();
    if (httpd_req_get_url_query_str(r, q, sizeof q) == ESP_OK && s) {
        if (httpd_query_key_value(q, "fs", v, sizeof v) == ESP_OK) s->set_framesize(s, atoi(v));
        if (httpd_query_key_value(q, "q", v, sizeof v) == ESP_OK) s->set_quality(s, atoi(v));
        if (httpd_query_key_value(q, "vflip", v, sizeof v) == ESP_OK) s->set_vflip(s, atoi(v));
        if (httpd_query_key_value(q, "hmirror", v, sizeof v) == ESP_OK) s->set_hmirror(s, atoi(v));
        if (httpd_query_key_value(q, "wb", v, sizeof v) == ESP_OK) s->set_wb_mode(s, atoi(v));   // 0 auto 1 sunny 2 cloudy 3 office 4 home
        if (httpd_query_key_value(q, "ae", v, sizeof v) == ESP_OK) s->set_ae_level(s, atoi(v));  // -2..2
        if (httpd_query_key_value(q, "bright", v, sizeof v) == ESP_OK) s->set_brightness(s, atoi(v));
        if (httpd_query_key_value(q, "sat", v, sizeof v) == ESP_OK) s->set_saturation(s, atoi(v));
        // raw sensor registers: reg=0x3a02&val=0x10 (&mask=0xff), or rd=0x3a02 to read it back
        if (httpd_query_key_value(q, "reg", v, sizeof v) == ESP_OK) {
            char w[8]; int reg = strtol(v, NULL, 0), val = 0, mask = 0xff;
            if (httpd_query_key_value(q, "val", w, sizeof w) == ESP_OK) val = strtol(w, NULL, 0);
            if (httpd_query_key_value(q, "mask", w, sizeof w) == ESP_OK) mask = strtol(w, NULL, 0);
            s->set_reg(s, reg, mask, val);
        }
        if (httpd_query_key_value(q, "rd", v, sizeof v) == ESP_OK) {
            char out[16]; int n = snprintf(out, sizeof out, "0x%02x", s->get_reg(s, strtol(v, NULL, 0), 0xff));
            return httpd_resp_send(r, out, n);
        }
        // radio and sensor knobs for throughput experiments
        if (httpd_query_key_value(q, "ps", v, sizeof v) == ESP_OK) esp_wifi_set_ps(atoi(v));                 // 0 none 1 min 2 max
        if (httpd_query_key_value(q, "txp", v, sizeof v) == ESP_OK) esp_wifi_set_max_tx_power(atoi(v));       // quarter dBm, 8..84
        if (httpd_query_key_value(q, "bw", v, sizeof v) == ESP_OK) esp_wifi_set_bandwidth(WIFI_IF_STA, atoi(v)); // 1 HT20, 2 HT40
        if (httpd_query_key_value(q, "proto", v, sizeof v) == ESP_OK) esp_wifi_set_protocol(WIFI_IF_STA, atoi(v)); // 1 b, 2 g, 4 n bit mask
        if (httpd_query_key_value(q, "xclk", v, sizeof v) == ESP_OK) s->set_xclk(s, LEDC_TIMER_0, atoi(v));    // MHz
        if (httpd_query_key_value(q, "aec", v, sizeof v) == ESP_OK) s->set_exposure_ctrl(s, atoi(v));
        if (httpd_query_key_value(q, "aecv", v, sizeof v) == ESP_OK) s->set_aec_value(s, atoi(v));             // manual exposure, needs aec=0
        if (httpd_query_key_value(q, "agc", v, sizeof v) == ESP_OK) s->set_gain_ctrl(s, atoi(v));
        if (httpd_query_key_value(q, "gain", v, sizeof v) == ESP_OK) s->set_agc_gain(s, atoi(v));              // needs agc=0
        if (httpd_query_key_value(q, "night", v, sizeof v) == ESP_OK) s->set_reg(s, 0x3a00, 0x04, atoi(v) ? 0x04 : 0);  // OV5640 night mode lets exposure stretch the frame
    }
    return httpd_resp_send(r, "ok", 2);
}
static void http_start(void) {
    httpd_config_t c = HTTPD_DEFAULT_CONFIG();
    c.max_open_sockets = 3; c.stack_size = 6144; c.core_id = 0;
    httpd_handle_t h;
    ESP_ERROR_CHECK(httpd_start(&h, &c));
    httpd_config_t c2 = HTTPD_DEFAULT_CONFIG();   // the stream gets its own server task so /status and /set stay responsive
    c2.server_port = 81; c2.ctrl_port = 32769; c2.max_open_sockets = 2; c2.stack_size = 6144; c2.core_id = STREAM_CORE;
    httpd_handle_t h2; ESP_ERROR_CHECK(httpd_start(&h2, &c2));
    httpd_uri_t us = {.uri = "/stream", .method = HTTP_GET, .handler = stream_h};
    httpd_register_uri_handler(h2, &us);
    httpd_uri_t u[] = {
        {.uri = "/snapshot", .method = HTTP_GET, .handler = snap_h},
        {.uri = "/status", .method = HTTP_GET, .handler = status_h},
        {.uri = "/set", .method = HTTP_GET, .handler = set_h},
        {.uri = "/bench", .method = HTTP_GET, .handler = bench_h},
        {.uri = "/blob", .method = HTTP_GET, .handler = blob_h},
    };
    for (int i = 0; i < 5; i++) httpd_register_uri_handler(h, &u[i]);
}

// ---- UDP: any datagram on UDP_PORT makes the sender the peer; frames go out as header(12 B)+<=1200 B chunks ----
// header: magic 'RC' u16, frame id u32, chunk idx u16, chunk count u16, flags u16 (LE)
static void udp_task(void *arg) {
    int s = socket(AF_INET, SOCK_DGRAM, 0);
    struct sockaddr_in me = {.sin_family = AF_INET, .sin_port = htons(UDP_PORT), .sin_addr.s_addr = htonl(INADDR_ANY)};
    bind(s, (struct sockaddr *)&me, sizeof me);
    struct timeval tv = {.tv_sec = 0, .tv_usec = 1000};
    setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv);
    struct sockaddr_in peer = {0}; int64_t peer_t = 0; uint32_t id = 0;
    static uint8_t pkt[12 + CHUNK];
    for (;;) {
        uint8_t rx[16]; struct sockaddr_in from; socklen_t fl = sizeof from;
        if (recvfrom(s, rx, sizeof rx, 0, (struct sockaddr *)&from, &fl) > 0) { peer = from; peer_t = esp_timer_get_time(); }
        if (!peer.sin_port || esp_timer_get_time() - peer_t > 3000000) { vTaskDelay(pdMS_TO_TICKS(20)); continue; }  // peer re-sends a keepalive every second
        camera_fb_t *fb = esp_camera_fb_get();
        if (!fb) continue;
        uint16_t cnt = (fb->len + CHUNK - 1) / CHUNK;
        for (uint16_t i = 0; i < cnt; i++) {
            size_t off = (size_t)i * CHUNK, n = fb->len - off < CHUNK ? fb->len - off : CHUNK;
            pkt[0] = 'R'; pkt[1] = 'C'; memcpy(pkt + 2, &id, 4); memcpy(pkt + 6, &i, 2); memcpy(pkt + 8, &cnt, 2); pkt[10] = pkt[11] = 0;
            memcpy(pkt + 12, fb->buf + off, n);
            sendto(s, pkt, 12 + n, 0, (struct sockaddr *)&peer, sizeof peer);
        }
        id++; g_udp_frames++; g_bytes += fb->len;
        esp_camera_fb_return(fb);
    }
}

static volatile esp_err_t g_cam_err = ESP_FAIL;
static volatile bool g_cam_done;
static void cam_init_task(void *a) {   // camera DMA/VSYNC interrupts are allocated on the core that runs esp_camera_init
    g_cam_err = cam_start(FRAMESIZE_VGA, 12); g_cam_done = true; vTaskDelete(NULL);
}

// ---- control stand-in: echo every datagram on port 7777 (same port as the car's UDP control), to measure RTT/loss under video ----
static void echo_task(void *arg) {
    int s = socket(AF_INET, SOCK_DGRAM, 0);
    struct sockaddr_in me = {.sin_family = AF_INET, .sin_port = htons(7777), .sin_addr.s_addr = htonl(INADDR_ANY)};
    bind(s, (struct sockaddr *)&me, sizeof me);
    uint8_t b[64];
    for (;;) {
        struct sockaddr_in from; socklen_t fl = sizeof from;
        int n = recvfrom(s, b, sizeof b, 0, (struct sockaddr *)&from, &fl);
        if (n > 0) sendto(s, b, n, 0, (struct sockaddr *)&from, fl);
    }
}

// The board's RGB LED (WS2812 on GPIO48) keeps whatever colour it last received; send it black so it draws nothing.
#define PIN_LED 48
static void led_off(void) {
    led_strip_handle_t strip;
    led_strip_config_t sc = { .strip_gpio_num = PIN_LED, .max_leds = 1 };
    led_strip_rmt_config_t rc = { .resolution_hz = 10 * 1000 * 1000 };
    if (led_strip_new_rmt_device(&sc, &rc, &strip) == ESP_OK) { led_strip_clear(strip); }
}

void app_main(void) {
    led_off();
    ESP_ERROR_CHECK(nvs_flash_init());
    #ifdef NOCAM
    esp_err_t e = ESP_FAIL;
#elif defined(CAM_CORE)
    xTaskCreatePinnedToCore(cam_init_task, "caminit", 4096, NULL, 5, NULL, CAM_CORE);
    while (!g_cam_done) vTaskDelay(1);
    esp_err_t e = g_cam_err;
#else
    esp_err_t e = cam_start(FRAMESIZE_VGA, 12);
#endif
    if (e != ESP_OK) { ESP_LOGE(TAG, "camera init failed 0x%x", e); }
    else { sensor_t *s = esp_camera_sensor_get(); ESP_LOGI(TAG, "sensor PID 0x%x", s->id.PID); }
    wifi_start();
    mdns_init(); mdns_hostname_set("rovi-cam");
    xTaskCreatePinnedToCore(echo_task, "echo", 3072, NULL, 10, NULL, 0);   // control-priority task, stays up even if the camera fails
    if (e == ESP_OK) { g_mu = xSemaphoreCreateMutex(); g_slot[0] = heap_caps_malloc(SLOT_MAX, MALLOC_CAP_SPIRAM); g_slot[1] = heap_caps_malloc(SLOT_MAX, MALLOC_CAP_SPIRAM); xTaskCreatePinnedToCore(cap_task, "cap", 3072, NULL, 6, NULL, CAP_CORE); http_start(); xTaskCreatePinnedToCore(udp_task, "udp", 6144, NULL, 5, NULL, 1); }
    uint32_t last = 0;
    for (;;) {
        vTaskDelay(pdMS_TO_TICKS(5000));
#ifdef CAM_OFF_AFTER_S
        static int t = 0; t += 5;
        if (t == CAM_OFF_AFTER_S) { esp_camera_deinit(); ESP_LOGW(TAG, "camera deinit: XCLK stopped"); }
#endif
        ESP_LOGI(TAG, "http frames %u udp frames %u, %u KB/s", (unsigned)g_frames, (unsigned)g_udp_frames, (unsigned)((g_bytes - last) / 5120));
        last = g_bytes;
    }
}
