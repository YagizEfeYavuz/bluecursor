#define _GNU_SOURCE
#include <errno.h>
#include <libei.h>
#include <poll.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/mman.h>
#include <unistd.h>
#include <xkbcommon/xkbcommon.h>
#include <xkbcommon/xkbcommon-keysyms.h>

/* Linux input-event-codes button constants */
#ifndef BTN_LEFT
#define BTN_LEFT 0x110
#define BTN_RIGHT 0x111
#define BTN_MIDDLE 0x112
#endif

typedef struct {
    struct ei *ei;
    struct ei_device *abs_dev;
    struct ei_device *kbd_dev;
    bool abs_resumed;
    bool kbd_resumed;
    bool abs_emulating;
    bool kbd_emulating;
    uint32_t seq;
    uint32_t region_w;
    uint32_t region_h;

    struct xkb_context *xkb_ctx;
    struct xkb_keymap *keymap;

    /* Modifier mask -> evdev keycode mapping derived from live keymap */
    struct {
        xkb_mod_mask_t mask;
        uint32_t evdev;
    } mod_keys[16];
    size_t num_mod_keys;
} EiState;

static void pump_events(EiState *st, int timeout_ms);

static uint32_t find_keysym_evdev(struct xkb_keymap *km, xkb_keysym_t target) {
    if (!km || target == XKB_KEY_NoSymbol) return 0;
    xkb_keycode_t min_kc = xkb_keymap_min_keycode(km);
    xkb_keycode_t max_kc = xkb_keymap_max_keycode(km);
    for (xkb_keycode_t kc = min_kc; kc <= max_kc; kc++) {
        xkb_level_index_t nlevels = xkb_keymap_num_levels_for_key(km, kc, 0);
        for (xkb_level_index_t lvl = 0; lvl < nlevels; lvl++) {
            const xkb_keysym_t *syms = NULL;
            int nsyms = xkb_keymap_key_get_syms_by_level(km, kc, 0, lvl, &syms);
            if (nsyms == 1 && syms[0] == target && kc >= 8) {
                return (uint32_t)(kc - 8);
            }
        }
    }
    return 0;
}

static void build_mod_table(EiState *st) {
    st->num_mod_keys = 0;
    if (!st->keymap) return;

    const xkb_keysym_t candidates[] = {
        XKB_KEY_Shift_L,
        XKB_KEY_Control_L,
        XKB_KEY_Alt_L,
        XKB_KEY_ISO_Level3_Shift,
        XKB_KEY_Super_L,
    };

    for (size_t i = 0; i < sizeof(candidates) / sizeof(candidates[0]); i++) {
        uint32_t evdev = find_keysym_evdev(st->keymap, candidates[i]);
        if (evdev == 0) continue;
        struct xkb_state *xs = xkb_state_new(st->keymap);
        if (!xs) continue;
        xkb_state_update_key(xs, evdev + 8, XKB_KEY_DOWN);
        xkb_mod_mask_t mask = xkb_state_serialize_mods(xs, XKB_STATE_MODS_EFFECTIVE);
        xkb_state_unref(xs);
        if (mask != 0 && st->num_mod_keys < 16) {
            st->mod_keys[st->num_mod_keys].mask = mask;
            st->mod_keys[st->num_mod_keys].evdev = evdev;
            st->num_mod_keys++;
        }
    }
}

static void load_keymap(EiState *st, struct ei_device *dev) {
    struct ei_keymap *ekm = ei_device_keyboard_get_keymap(dev);
    if (!ekm || ei_keymap_get_type(ekm) != EI_KEYMAP_TYPE_XKB) return;

    int kfd = ei_keymap_get_fd(ekm);
    size_t sz = ei_keymap_get_size(ekm);
    if (kfd < 0 || sz == 0) return;

    char *buf = mmap(NULL, sz, PROT_READ, MAP_PRIVATE, kfd, 0);
    if (buf == MAP_FAILED) return;

    if (st->keymap) {
        xkb_keymap_unref(st->keymap);
        st->keymap = NULL;
    }
    size_t len = (sz > 0 && buf[sz - 1] == '\0') ? sz - 1 : sz;
    st->keymap = xkb_keymap_new_from_buffer(
        st->xkb_ctx, buf, len, XKB_KEYMAP_FORMAT_TEXT_V1, XKB_KEYMAP_COMPILE_NO_FLAGS
    );
    munmap(buf, sz);
    build_mod_table(st);
}

static void handle_event(EiState *st, struct ei_event *ev) {
    enum ei_event_type t = ei_event_get_type(ev);
    switch (t) {
        case EI_EVENT_SEAT_ADDED: {
            struct ei_seat *seat = ei_event_get_seat(ev);
            ei_seat_bind_capabilities(
                seat,
                EI_DEVICE_CAP_POINTER_ABSOLUTE,
                EI_DEVICE_CAP_KEYBOARD,
                EI_DEVICE_CAP_SCROLL,
                EI_DEVICE_CAP_BUTTON,
                NULL
            );
            break;
        }
        case EI_EVENT_DEVICE_ADDED: {
            struct ei_device *d = ei_event_get_device(ev);
            if (ei_device_has_capability(d, EI_DEVICE_CAP_POINTER_ABSOLUTE) && !st->abs_dev) {
                st->abs_dev = ei_device_ref(d);
                struct ei_region *reg = ei_device_get_region(d, 0);
                if (reg) {
                    st->region_w = ei_region_get_width(reg);
                    st->region_h = ei_region_get_height(reg);
                }
            }
            if (ei_device_has_capability(d, EI_DEVICE_CAP_KEYBOARD) && !st->kbd_dev) {
                st->kbd_dev = ei_device_ref(d);
                load_keymap(st, d);
            }
            break;
        }
        case EI_EVENT_DEVICE_RESUMED: {
            struct ei_device *d = ei_event_get_device(ev);
            if (d == st->abs_dev) {
                st->abs_resumed = true;
                if (!st->abs_emulating) {
                    ei_device_start_emulating(d, ++st->seq);
                    st->abs_emulating = true;
                }
            }
            if (d == st->kbd_dev) {
                st->kbd_resumed = true;
                if (!st->kbd_emulating) {
                    ei_device_start_emulating(d, ++st->seq);
                    st->kbd_emulating = true;
                }
            }
            break;
        }
        case EI_EVENT_DEVICE_PAUSED: {
            struct ei_device *d = ei_event_get_device(ev);
            if (d == st->abs_dev) {
                st->abs_resumed = false;
                st->abs_emulating = false;
            }
            if (d == st->kbd_dev) {
                st->kbd_resumed = false;
                st->kbd_emulating = false;
            }
            break;
        }
        case EI_EVENT_DEVICE_REMOVED: {
            struct ei_device *d = ei_event_get_device(ev);
            if (d == st->abs_dev) {
                ei_device_unref(st->abs_dev);
                st->abs_dev = NULL;
                st->abs_resumed = false;
                st->abs_emulating = false;
            }
            if (d == st->kbd_dev) {
                ei_device_unref(st->kbd_dev);
                st->kbd_dev = NULL;
                st->kbd_resumed = false;
                st->kbd_emulating = false;
            }
            break;
        }
        default:
            break;
    }
}

static void pump_events(EiState *st, int timeout_ms) {
    struct pollfd pfd = { .fd = ei_get_fd(st->ei), .events = POLLIN };
    if (poll(&pfd, 1, timeout_ms) > 0) {
        ei_dispatch(st->ei);
    }
    struct ei_event *ev;
    while ((ev = ei_get_event(st->ei)) != NULL) {
        handle_event(st, ev);
        ei_event_unref(ev);
    }
}

static void flush_ei(EiState *st) {
    pump_events(st, 0);
}

static void send_abs_move(EiState *st, double x, double y) {
    if (!st->abs_dev || !st->abs_resumed) return;
    ei_device_pointer_motion_absolute(st->abs_dev, x, y);
    ei_device_frame(st->abs_dev, ei_now(st->ei));
    flush_ei(st);
}

static void send_button(EiState *st, uint32_t btn, bool press) {
    if (!st->abs_dev || !st->abs_resumed) return;
    ei_device_button_button(st->abs_dev, btn, press);
    ei_device_frame(st->abs_dev, ei_now(st->ei));
    flush_ei(st);
}

static void send_key(EiState *st, uint32_t evdev, bool press) {
    if (!st->kbd_dev || !st->kbd_resumed || evdev == 0) return;
    ei_device_keyboard_key(st->kbd_dev, evdev, press);
    ei_device_frame(st->kbd_dev, ei_now(st->ei));
    flush_ei(st);
}

static int find_keysym_key_and_mods(
    struct xkb_keymap *km,
    xkb_keysym_t sym,
    uint32_t *out_evdev,
    xkb_mod_mask_t *out_mod
) {
    if (!km || sym == XKB_KEY_NoSymbol) return 0;
    xkb_keycode_t min_kc = xkb_keymap_min_keycode(km);
    xkb_keycode_t max_kc = xkb_keymap_max_keycode(km);
    for (xkb_keycode_t kc = min_kc; kc <= max_kc; kc++) {
        xkb_level_index_t nlevels = xkb_keymap_num_levels_for_key(km, kc, 0);
        for (xkb_level_index_t lvl = 0; lvl < nlevels; lvl++) {
            const xkb_keysym_t *syms = NULL;
            int nsyms = xkb_keymap_key_get_syms_by_level(km, kc, 0, lvl, &syms);
            if (nsyms == 1 && syms[0] == sym && kc >= 8) {
                xkb_mod_mask_t masks[8];
                size_t nm = xkb_keymap_key_get_mods_for_level(km, kc, 0, lvl, masks, 8);
                *out_evdev = (uint32_t)(kc - 8);
                *out_mod = (nm > 0) ? masks[0] : 0;
                return 1;
            }
        }
    }
    return 0;
}

static int press_with_mods(EiState *st, uint32_t evdev, xkb_mod_mask_t mod_mask) {
    uint32_t held[8];
    size_t n_held = 0;
    xkb_mod_mask_t remaining = mod_mask;

    for (size_t i = 0; i < st->num_mod_keys && remaining != 0; i++) {
        if ((remaining & st->mod_keys[i].mask) == st->mod_keys[i].mask) {
            held[n_held++] = st->mod_keys[i].evdev;
            remaining &= ~st->mod_keys[i].mask;
        }
    }
    if (remaining != 0) {
        return 0; /* Unsupported modifier combination */
    }

    for (size_t i = 0; i < n_held; i++) {
        send_key(st, held[i], true);
        usleep(400);
    }
    send_key(st, evdev, true);
    usleep(1200);
    send_key(st, evdev, false);
    usleep(400);
    for (size_t i = n_held; i > 0; i--) {
        send_key(st, held[i - 1], false);
        usleep(400);
    }
    return 1;
}

static xkb_keysym_t resolve_named_key(const char *name) {
    if (strcasecmp(name, "enter") == 0 || strcasecmp(name, "return") == 0) return XKB_KEY_Return;
    if (strcasecmp(name, "esc") == 0 || strcasecmp(name, "escape") == 0) return XKB_KEY_Escape;
    if (strcasecmp(name, "tab") == 0) return XKB_KEY_Tab;
    if (strcasecmp(name, "backspace") == 0 || strcasecmp(name, "bs") == 0) return XKB_KEY_BackSpace;
    if (strcasecmp(name, "delete") == 0 || strcasecmp(name, "del") == 0) return XKB_KEY_Delete;
    if (strcasecmp(name, "space") == 0) return XKB_KEY_space;
    if (strcasecmp(name, "up") == 0) return XKB_KEY_Up;
    if (strcasecmp(name, "down") == 0) return XKB_KEY_Down;
    if (strcasecmp(name, "left") == 0) return XKB_KEY_Left;
    if (strcasecmp(name, "right") == 0) return XKB_KEY_Right;
    if (strcasecmp(name, "home") == 0) return XKB_KEY_Home;
    if (strcasecmp(name, "end") == 0) return XKB_KEY_End;
    if (strcasecmp(name, "pageup") == 0 || strcasecmp(name, "page_up") == 0 || strcasecmp(name, "pgup") == 0) return XKB_KEY_Page_Up;
    if (strcasecmp(name, "pagedown") == 0 || strcasecmp(name, "page_down") == 0 || strcasecmp(name, "pgdn") == 0) return XKB_KEY_Page_Down;
    if (strcasecmp(name, "insert") == 0 || strcasecmp(name, "ins") == 0) return XKB_KEY_Insert;
    if (strcasecmp(name, "print") == 0 || strcasecmp(name, "prtsc") == 0) return XKB_KEY_Print;
    if (strcasecmp(name, "capslock") == 0 || strcasecmp(name, "caps_lock") == 0) return XKB_KEY_Caps_Lock;
    if (strcasecmp(name, "ctrl") == 0 || strcasecmp(name, "control") == 0 || strcasecmp(name, "ctrl_l") == 0) return XKB_KEY_Control_L;
    if (strcasecmp(name, "shift") == 0 || strcasecmp(name, "shift_l") == 0) return XKB_KEY_Shift_L;
    if (strcasecmp(name, "alt") == 0 || strcasecmp(name, "alt_l") == 0) return XKB_KEY_Alt_L;
    if (strcasecmp(name, "altgr") == 0) return XKB_KEY_ISO_Level3_Shift;
    if (strcasecmp(name, "super") == 0 || strcasecmp(name, "meta") == 0 || strcasecmp(name, "win") == 0 || strcasecmp(name, "cmd") == 0) return XKB_KEY_Super_L;

    if (strlen(name) == 1 && name[0] >= 'A' && name[0] <= 'Z') {
        char lower[2] = { (char)(name[0] - 'A' + 'a'), '\0' };
        xkb_keysym_t lsym = xkb_keysym_from_name(lower, XKB_KEYSYM_NO_FLAGS);
        if (lsym != XKB_KEY_NoSymbol) return lsym;
    }

    xkb_keysym_t sym = xkb_keysym_from_name(name, XKB_KEYSYM_CASE_INSENSITIVE);
    if (sym != XKB_KEY_NoSymbol) return sym;
    return XKB_KEY_NoSymbol;
}

static int hex_val(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

static size_t hex_decode(const char *hex, uint8_t *out, size_t max_out) {
    size_t n = 0;
    while (hex[0] && hex[1] && n < max_out) {
        int hi = hex_val(hex[0]);
        int lo = hex_val(hex[1]);
        if (hi < 0 || lo < 0) break;
        out[n++] = (uint8_t)((hi << 4) | lo);
        hex += 2;
    }
    return n;
}

static uint32_t next_utf8(const uint8_t **p, const uint8_t *end) {
    const uint8_t *s = *p;
    if (s >= end) return 0;
    uint8_t c = *s;
    if (c < 0x80) { *p = s + 1; return c; }
    if ((c & 0xE0) == 0xC0 && s + 1 < end) {
        uint32_t cp = ((uint32_t)(c & 0x1F) << 6) | (s[1] & 0x3F);
        *p = s + 2;
        return cp;
    }
    if ((c & 0xF0) == 0xE0 && s + 2 < end) {
        uint32_t cp = ((uint32_t)(c & 0x0F) << 12) | ((uint32_t)(s[1] & 0x3F) << 6) | (s[2] & 0x3F);
        *p = s + 3;
        return cp;
    }
    if ((c & 0xF8) == 0xF0 && s + 3 < end) {
        uint32_t cp = ((uint32_t)(c & 0x07) << 18) | ((uint32_t)(s[1] & 0x3F) << 12) | ((uint32_t)(s[2] & 0x3F) << 6) | (s[3] & 0x3F);
        *p = s + 4;
        return cp;
    }
    *p = s + 1;
    return 0xFFFD;
}

int main(int argc, char **argv) {
    int fd = -1;
    for (int i = 1; i < argc - 1; i++) {
        if (strcmp(argv[i], "--fd") == 0) {
            fd = atoi(argv[i + 1]);
        }
    }
    if (fd < 0) {
        fprintf(stderr, "Usage: %s --fd <eis_fd>\n", argv[0]);
        return 1;
    }

    EiState st = {0};
    st.xkb_ctx = xkb_context_new(XKB_CONTEXT_NO_FLAGS);
    st.ei = ei_new_sender(NULL);
    if (!st.ei) return 2;
    ei_configure_name(st.ei, "bluecursor-ai");
    if (ei_setup_backend_fd(st.ei, fd) != 0) return 3;

    /* Wait up to 2s for pointer + keyboard devices to resume */
    for (int i = 0; i < 40 && (!st.abs_resumed || !st.kbd_resumed); i++) {
        pump_events(&st, 50);
    }
    if (!st.abs_resumed) {
        fprintf(stderr, "EIS absolute pointer did not resume\n");
        return 4;
    }

    setvbuf(stdout, NULL, _IOLBF, 0);
    const char *layout = st.keymap ? xkb_keymap_layout_get_name(st.keymap, 0) : "unknown";
    printf("{\"ok\":true,\"ready\":true,\"w\":%u,\"h\":%u,\"kbd\":%s,\"layout\":\"%s\"}\n",
           st.region_w, st.region_h, st.kbd_resumed ? "true" : "false", layout ? layout : "unknown");

    char line[65536];
    while (fgets(line, sizeof(line), stdin) != NULL) {
        size_t len = strlen(line);
        while (len > 0 && (line[len - 1] == '\n' || line[len - 1] == '\r')) line[--len] = '\0';
        if (len == 0) continue;

        pump_events(&st, 0);

        if (strcmp(line, "PING") == 0) {
            printf("{\"ok\":true,\"pong\":true,\"abs\":%s,\"kbd\":%s,\"w\":%u,\"h\":%u}\n",
                   st.abs_resumed ? "true" : "false",
                   st.kbd_resumed ? "true" : "false",
                   st.region_w, st.region_h);
        } else if (strcmp(line, "QUIT") == 0) {
            printf("{\"ok\":true,\"quit\":true}\n");
            break;
        } else if (strncmp(line, "MOVE ", 5) == 0) {
            double x = 0, y = 0;
            if (sscanf(line + 5, "%lf %lf", &x, &y) == 2) {
                send_abs_move(&st, x, y);
                printf("{\"ok\":true}\n");
            } else {
                printf("{\"ok\":false,\"error\":\"bad MOVE args\"}\n");
            }
        } else if (strncmp(line, "BUTTON ", 7) == 0) {
            uint32_t btn = 0;
            int press = 0;
            if (sscanf(line + 7, "%u %d", &btn, &press) == 2) {
                send_button(&st, btn, press != 0);
                printf("{\"ok\":true}\n");
            } else {
                printf("{\"ok\":false,\"error\":\"bad BUTTON args\"}\n");
            }
        } else if (strncmp(line, "CLICK ", 6) == 0) {
            double x = 0, y = 0, rx = 0, ry = 0;
            uint32_t btn = BTN_LEFT;
            int count = 1, hold_ms = 6, restore = 0;
            if (sscanf(line + 6, "%lf %lf %u %d %d %d %lf %lf",
                       &x, &y, &btn, &count, &hold_ms, &restore, &rx, &ry) == 8) {
                send_abs_move(&st, x, y);
                usleep(1500);
                for (int c = 0; c < count; c++) {
                    send_button(&st, btn, true);
                    usleep((useconds_t)(hold_ms * 1000));
                    send_button(&st, btn, false);
                    if (c + 1 < count) usleep(18000);
                }
                if (restore) {
                    usleep(1500);
                    send_abs_move(&st, rx, ry);
                }
                printf("{\"ok\":true}\n");
            } else {
                printf("{\"ok\":false,\"error\":\"bad CLICK args\"}\n");
            }
        } else if (strncmp(line, "SCROLL ", 7) == 0) {
            double x = 0, y = 0, rx = 0, ry = 0;
            int32_t dx = 0, dy = 0;
            int restore = 0;
            if (sscanf(line + 7, "%lf %lf %d %d %d %lf %lf",
                       &x, &y, &dx, &dy, &restore, &rx, &ry) == 7) {
                send_abs_move(&st, x, y);
                usleep(1500);
                if (st.abs_dev && st.abs_resumed) {
                    ei_device_scroll_discrete(st.abs_dev, dx * 120, dy * 120);
                    ei_device_frame(st.abs_dev, ei_now(st.ei));
                    ei_device_scroll_stop(st.abs_dev, dx != 0, dy != 0);
                    ei_device_frame(st.abs_dev, ei_now(st.ei));
                    flush_ei(&st);
                }
                if (restore) {
                    usleep(1500);
                    send_abs_move(&st, rx, ry);
                }
                printf("{\"ok\":true}\n");
            } else {
                printf("{\"ok\":false,\"error\":\"bad SCROLL args\"}\n");
            }
        } else if (strncmp(line, "KEYSTATE ", 9) == 0) {
            char key_name[128] = {0};
            int press = 0;
            if (sscanf(line + 9, "%127s %d", key_name, &press) == 2 && st.kbd_resumed) {
                xkb_keysym_t sym = resolve_named_key(key_name);
                if (sym == XKB_KEY_NoSymbol && strlen(key_name) > 0) {
                    const uint8_t *p = (const uint8_t *)key_name;
                    uint32_t cp = next_utf8(&p, p + strlen(key_name));
                    if (*p == '\0') sym = xkb_utf32_to_keysym(cp);
                }
                uint32_t evdev = 0;
                xkb_mod_mask_t mod = 0;
                if (find_keysym_key_and_mods(st.keymap, sym, &evdev, &mod)) {
                    send_key(&st, evdev, press != 0);
                    printf("{\"ok\":true}\n");
                } else {
                    printf("{\"ok\":false,\"error\":\"unknown key\"}\n");
                }
            } else {
                printf("{\"ok\":false,\"error\":\"bad KEYSTATE args\"}\n");
            }
        } else if (strncmp(line, "COMBO ", 6) == 0) {
            char *spec = line + 6;
            uint32_t keys[16];
            size_t nkeys = 0;
            bool ok = true;
            xkb_mod_mask_t extra_mods = 0;

            char *saveptr = NULL;
            char *tok = strtok_r(spec, "+", &saveptr);
            while (tok != NULL) {
                if (nkeys >= 16) { ok = false; break; }
                xkb_keysym_t sym = resolve_named_key(tok);
                if (sym == XKB_KEY_NoSymbol && strlen(tok) > 0) {
                    const uint8_t *p = (const uint8_t *)tok;
                    uint32_t cp = next_utf8(&p, p + strlen(tok));
                    if (*p == '\0') sym = xkb_utf32_to_keysym(cp);
                }
                uint32_t evdev = 0;
                xkb_mod_mask_t mod = 0;
                if (!find_keysym_key_and_mods(st.keymap, sym, &evdev, &mod)) {
                    ok = false;
                    break;
                }
                /* If non-modifier needs shift/altgr (like '+' or '?' inside a combo), merge it */
                extra_mods |= mod;
                keys[nkeys++] = evdev;
                tok = strtok_r(NULL, "+", &saveptr);
            }
            if (!ok || nkeys == 0 || !st.kbd_resumed) {
                printf("{\"ok\":false,\"error\":\"unknown combo key\"}\n");
            } else {
                uint32_t mod_evdevs[8];
                size_t nmods = 0;
                xkb_mod_mask_t rem = extra_mods;
                for (size_t i = 0; i < st.num_mod_keys && rem != 0; i++) {
                    if ((rem & st.mod_keys[i].mask) == st.mod_keys[i].mask) {
                        bool already = false;
                        for (size_t j = 0; j < nkeys; j++) {
                            if (keys[j] == st.mod_keys[i].evdev) already = true;
                        }
                        if (!already) mod_evdevs[nmods++] = st.mod_keys[i].evdev;
                        rem &= ~st.mod_keys[i].mask;
                    }
                }
                for (size_t i = 0; i < nmods; i++) { send_key(&st, mod_evdevs[i], true); usleep(400); }
                for (size_t i = 0; i < nkeys; i++) { send_key(&st, keys[i], true); usleep(600); }
                usleep(2500);
                for (size_t i = nkeys; i > 0; i--) { send_key(&st, keys[i - 1], false); usleep(400); }
                for (size_t i = nmods; i > 0; i--) { send_key(&st, mod_evdevs[i - 1], false); usleep(400); }
                printf("{\"ok\":true}\n");
            }
        } else if (strncmp(line, "TYPEHEX ", 8) == 0) {
            const char *hex = line + 8;
            uint8_t buf[16384];
            size_t nbytes = hex_decode(hex, buf, sizeof(buf));
            const uint8_t *p = buf;
            const uint8_t *end = buf + nbytes;
            size_t typed = 0;
            size_t failed = 0;
            while (p < end) {
                uint32_t cp = next_utf8(&p, end);
                xkb_keysym_t sym = xkb_utf32_to_keysym(cp);
                if (cp == '\n') sym = XKB_KEY_Return;
                else if (cp == '\t') sym = XKB_KEY_Tab;
                uint32_t evdev = 0;
                xkb_mod_mask_t mod = 0;
                if (find_keysym_key_and_mods(st.keymap, sym, &evdev, &mod) &&
                    press_with_mods(&st, evdev, mod)) {
                    typed++;
                    usleep(1200);
                } else {
                    failed++;
                }
            }
            printf("{\"ok\":true,\"typed\":%zu,\"failed\":%zu}\n", typed, failed);
        } else if (strncmp(line, "CAN_TYPE ", 9) == 0) {
            const char *hex = line + 9;
            uint8_t buf[16384];
            size_t nbytes = hex_decode(hex, buf, sizeof(buf));
            const uint8_t *p = buf;
            const uint8_t *end = buf + nbytes;
            bool all_ok = true;
            while (p < end) {
                uint32_t cp = next_utf8(&p, end);
                xkb_keysym_t sym = xkb_utf32_to_keysym(cp);
                if (cp == '\n') sym = XKB_KEY_Return;
                else if (cp == '\t') sym = XKB_KEY_Tab;
                uint32_t evdev = 0;
                xkb_mod_mask_t mod = 0;
                if (!find_keysym_key_and_mods(st.keymap, sym, &evdev, &mod)) {
                    all_ok = false;
                    break;
                }
                xkb_mod_mask_t rem = mod;
                for (size_t i = 0; i < st.num_mod_keys && rem != 0; i++) {
                    if ((rem & st.mod_keys[i].mask) == st.mod_keys[i].mask) rem &= ~st.mod_keys[i].mask;
                }
                if (rem != 0) { all_ok = false; break; }
            }
            printf("{\"ok\":true,\"can_type\":%s}\n", all_ok ? "true" : "false");
        } else {
            printf("{\"ok\":false,\"error\":\"unknown command\"}\n");
        }
    }

    if (st.abs_dev && st.abs_emulating) ei_device_stop_emulating(st.abs_dev);
    if (st.kbd_dev && st.kbd_emulating) ei_device_stop_emulating(st.kbd_dev);
    if (st.abs_dev) ei_device_unref(st.abs_dev);
    if (st.kbd_dev) ei_device_unref(st.kbd_dev);
    if (st.keymap) xkb_keymap_unref(st.keymap);
    if (st.xkb_ctx) xkb_context_unref(st.xkb_ctx);
    ei_unref(st.ei);
    return 0;
}
