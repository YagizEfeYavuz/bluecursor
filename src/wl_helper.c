#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <poll.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>
#include <wayland-client.h>
#include <xkbcommon/xkbcommon.h>
#include <xkbcommon/xkbcommon-keysyms.h>

#include "virtual-keyboard-unstable-v1-client-protocol.h"
#include "wlr-virtual-pointer-unstable-v1-client-protocol.h"

#ifndef BTN_LEFT
#define BTN_LEFT 0x110
#define BTN_RIGHT 0x111
#define BTN_MIDDLE 0x112
#endif

typedef struct {
    struct wl_display *display;
    struct wl_registry *registry;
    struct wl_seat *seat;
    struct wl_keyboard *wl_kbd;
    struct zwlr_virtual_pointer_manager_v1 *vptr_mgr;
    struct zwlr_virtual_pointer_v1 *vptr;
    struct zwp_virtual_keyboard_manager_v1 *vkbd_mgr;
    struct zwp_virtual_keyboard_v1 *vkbd;

    uint32_t region_w;
    uint32_t region_h;
    int32_t origin_x;
    int32_t origin_y;
    bool cli_size_set;

    struct xkb_context *xkb_ctx;
    struct xkb_keymap *keymap;
    struct xkb_state *xkb_state;
    bool kbd_ready;
    bool keymap_uploaded;
    char *raw_keymap;
    size_t raw_keymap_size;

    struct {
        xkb_mod_mask_t mask;
        uint32_t evdev;
    } mod_keys[16];
    size_t num_mod_keys;
} WlState;

static uint32_t now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint32_t)((uint64_t)ts.tv_sec * 1000ULL + (uint64_t)ts.tv_nsec / 1000000ULL);
}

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

static void build_mod_table(WlState *st) {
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

static bool upload_keymap_buffer(WlState *st, const char *buf, size_t size) {
    if (!st->vkbd || !buf || size == 0) return false;
    int fd = memfd_create("bluecursor-keymap", MFD_CLOEXEC);
    if (fd < 0) return false;
    size_t written = 0;
    while (written < size) {
        ssize_t n = write(fd, buf + written, size - written);
        if (n <= 0) {
            if (errno == EINTR) continue;
            close(fd);
            return false;
        }
        written += (size_t)n;
    }
    lseek(fd, 0, SEEK_SET);
    zwp_virtual_keyboard_v1_keymap(st->vkbd, WL_KEYBOARD_KEYMAP_FORMAT_XKB_V1, fd, (uint32_t)size);
    close(fd);
    st->keymap_uploaded = true;
    st->kbd_ready = true;
    return true;
}

static void apply_keymap_text(WlState *st, const char *buf, size_t size) {
    if (!buf || size == 0) return;
    size_t len = (size > 0 && buf[size - 1] == '\0') ? size - 1 : size;
    struct xkb_keymap *km = xkb_keymap_new_from_buffer(
        st->xkb_ctx, buf, len, XKB_KEYMAP_FORMAT_TEXT_V1, XKB_KEYMAP_COMPILE_NO_FLAGS
    );
    if (!km) return;

    if (st->xkb_state) {
        xkb_state_unref(st->xkb_state);
        st->xkb_state = NULL;
    }
    if (st->keymap) {
        xkb_keymap_unref(st->keymap);
        st->keymap = NULL;
    }
    st->keymap = km;
    st->xkb_state = xkb_state_new(km);
    build_mod_table(st);

    free(st->raw_keymap);
    st->raw_keymap = malloc(len + 1);
    if (st->raw_keymap) {
        memcpy(st->raw_keymap, buf, len);
        st->raw_keymap[len] = '\0';
        st->raw_keymap_size = len + 1;
        if (st->vkbd) {
            upload_keymap_buffer(st, st->raw_keymap, st->raw_keymap_size);
        }
    }
}

/* wl_keyboard listener: receive live compositor XKB keymap */
static void kbd_keymap(void *data, struct wl_keyboard *kbd, uint32_t format, int32_t fd, uint32_t size) {
    (void)kbd;
    WlState *st = (WlState *)data;
    if (format == WL_KEYBOARD_KEYMAP_FORMAT_XKB_V1 && fd >= 0 && size > 0) {
        char *buf = mmap(NULL, size, PROT_READ, MAP_PRIVATE, fd, 0);
        if (buf != MAP_FAILED) {
            apply_keymap_text(st, buf, size);
            munmap(buf, size);
        }
    }
    if (fd >= 0) close(fd);
}

static void kbd_enter(void *data, struct wl_keyboard *kbd, uint32_t serial, struct wl_surface *surf, struct wl_array *keys) {
    (void)data; (void)kbd; (void)serial; (void)surf; (void)keys;
}
static void kbd_leave(void *data, struct wl_keyboard *kbd, uint32_t serial, struct wl_surface *surf) {
    (void)data; (void)kbd; (void)serial; (void)surf;
}
static void kbd_key(void *data, struct wl_keyboard *kbd, uint32_t serial, uint32_t time, uint32_t key, uint32_t state) {
    (void)data; (void)kbd; (void)serial; (void)time; (void)key; (void)state;
}
static void kbd_modifiers(void *data, struct wl_keyboard *kbd, uint32_t serial, uint32_t dep, uint32_t lat, uint32_t loc, uint32_t grp) {
    (void)data; (void)kbd; (void)serial; (void)dep; (void)lat; (void)loc; (void)grp;
}
static void kbd_repeat_info(void *data, struct wl_keyboard *kbd, int32_t rate, int32_t delay) {
    (void)data; (void)kbd; (void)rate; (void)delay;
}

static const struct wl_keyboard_listener kbd_listener = {
    .keymap = kbd_keymap,
    .enter = kbd_enter,
    .leave = kbd_leave,
    .key = kbd_key,
    .modifiers = kbd_modifiers,
    .repeat_info = kbd_repeat_info,
};

/* wl_seat listener */
static void seat_capabilities(void *data, struct wl_seat *seat, uint32_t caps) {
    WlState *st = (WlState *)data;
    if ((caps & WL_SEAT_CAPABILITY_KEYBOARD) && !st->wl_kbd) {
        st->wl_kbd = wl_seat_get_keyboard(seat);
        wl_keyboard_add_listener(st->wl_kbd, &kbd_listener, st);
    }
}

static void seat_name(void *data, struct wl_seat *seat, const char *name) {
    (void)data; (void)seat; (void)name;
}

static const struct wl_seat_listener seat_listener = {
    .capabilities = seat_capabilities,
    .name = seat_name,
};

/* wl_output listener (fallback if --width/--height not provided) */
static void output_geometry(void *data, struct wl_output *o, int32_t x, int32_t y, int32_t pw, int32_t ph,
                            int32_t sub, const char *make, const char *model, int32_t transform) {
    (void)data; (void)o; (void)x; (void)y; (void)pw; (void)ph; (void)sub; (void)make; (void)model; (void)transform;
}
static void output_mode(void *data, struct wl_output *o, uint32_t flags, int32_t w, int32_t h, int32_t refresh) {
    (void)o; (void)refresh;
    WlState *st = (WlState *)data;
    if (!st->cli_size_set && (flags & WL_OUTPUT_MODE_CURRENT) && w > 0 && h > 0) {
        if ((uint32_t)w > st->region_w) st->region_w = (uint32_t)w;
        if ((uint32_t)h > st->region_h) st->region_h = (uint32_t)h;
    }
}
static void output_done(void *data, struct wl_output *o) { (void)data; (void)o; }
static void output_scale(void *data, struct wl_output *o, int32_t factor) { (void)data; (void)o; (void)factor; }
static void output_name(void *data, struct wl_output *o, const char *name) { (void)data; (void)o; (void)name; }
static void output_description(void *data, struct wl_output *o, const char *desc) { (void)data; (void)o; (void)desc; }

static const struct wl_output_listener output_listener = {
    .geometry = output_geometry,
    .mode = output_mode,
    .done = output_done,
    .scale = output_scale,
    .name = output_name,
    .description = output_description,
};

/* wl_registry listener */
static void registry_global(void *data, struct wl_registry *reg, uint32_t name, const char *iface, uint32_t ver) {
    WlState *st = (WlState *)data;
    if (strcmp(iface, wl_seat_interface.name) == 0 && !st->seat) {
        uint32_t bind_v = ver < 7 ? ver : 7;
        st->seat = wl_registry_bind(reg, name, &wl_seat_interface, bind_v);
        wl_seat_add_listener(st->seat, &seat_listener, st);
    } else if (strcmp(iface, zwlr_virtual_pointer_manager_v1_interface.name) == 0 && !st->vptr_mgr) {
        uint32_t bind_v = ver < 2 ? ver : 2;
        st->vptr_mgr = wl_registry_bind(reg, name, &zwlr_virtual_pointer_manager_v1_interface, bind_v);
    } else if (strcmp(iface, zwp_virtual_keyboard_manager_v1_interface.name) == 0 && !st->vkbd_mgr) {
        st->vkbd_mgr = wl_registry_bind(reg, name, &zwp_virtual_keyboard_manager_v1_interface, 1);
    } else if (strcmp(iface, wl_output_interface.name) == 0 && !st->cli_size_set) {
        uint32_t bind_v = ver < 4 ? ver : 4;
        struct wl_output *out = wl_registry_bind(reg, name, &wl_output_interface, bind_v);
        wl_output_add_listener(out, &output_listener, st);
    }
}

static void registry_global_remove(void *data, struct wl_registry *reg, uint32_t name) {
    (void)data; (void)reg; (void)name;
}

static const struct wl_registry_listener registry_listener = {
    .global = registry_global,
    .global_remove = registry_global_remove,
};

static void flush_wl(WlState *st) {
    wl_display_dispatch_pending(st->display);
    wl_display_flush(st->display);
}

static void send_abs_move(WlState *st, double x, double y) {
    if (!st->vptr || st->region_w == 0 || st->region_h == 0) return;
    double rx = x - (double)st->origin_x;
    double ry = y - (double)st->origin_y;
    if (rx < 0.0) rx = 0.0;
    if (ry < 0.0) ry = 0.0;
    if (rx > (double)(st->region_w - 1)) rx = (double)(st->region_w - 1);
    if (ry > (double)(st->region_h - 1)) ry = (double)(st->region_h - 1);

    /* Subpixel precision (100x) prevents quantization drift on wlr_virtual_pointer */
    uint32_t ux = (uint32_t)llround(rx * 100.0);
    uint32_t uy = (uint32_t)llround(ry * 100.0);
    uint32_t ex = st->region_w * 100U;
    uint32_t ey = st->region_h * 100U;

    zwlr_virtual_pointer_v1_motion_absolute(st->vptr, now_ms(), ux, uy, ex, ey);
    zwlr_virtual_pointer_v1_frame(st->vptr);
    flush_wl(st);
}

static void send_button(WlState *st, uint32_t btn, bool press) {
    if (!st->vptr) return;
    zwlr_virtual_pointer_v1_button(
        st->vptr,
        now_ms(),
        btn,
        press ? WL_POINTER_BUTTON_STATE_PRESSED : WL_POINTER_BUTTON_STATE_RELEASED
    );
    zwlr_virtual_pointer_v1_frame(st->vptr);
    flush_wl(st);
}

static void send_key(WlState *st, uint32_t evdev, bool press) {
    if (!st->vkbd || !st->kbd_ready || evdev == 0) return;
    zwp_virtual_keyboard_v1_key(
        st->vkbd,
        now_ms(),
        evdev,
        press ? WL_KEYBOARD_KEY_STATE_PRESSED : WL_KEYBOARD_KEY_STATE_RELEASED
    );
    if (st->xkb_state) {
        xkb_state_update_key(st->xkb_state, evdev + 8, press ? XKB_KEY_DOWN : XKB_KEY_UP);
        xkb_mod_mask_t dep = xkb_state_serialize_mods(st->xkb_state, XKB_STATE_MODS_DEPRESSED);
        xkb_mod_mask_t lat = xkb_state_serialize_mods(st->xkb_state, XKB_STATE_MODS_LATCHED);
        xkb_mod_mask_t loc = xkb_state_serialize_mods(st->xkb_state, XKB_STATE_MODS_LOCKED);
        xkb_layout_index_t grp = xkb_state_serialize_layout(st->xkb_state, XKB_STATE_LAYOUT_EFFECTIVE);
        zwp_virtual_keyboard_v1_modifiers(st->vkbd, dep, lat, loc, grp);
    }
    flush_wl(st);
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

static int press_with_mods(WlState *st, uint32_t evdev, xkb_mod_mask_t mod_mask) {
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
        return 0;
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

static void init_fallback_keymap(WlState *st, const char *layout, const char *variant) {
    struct xkb_rule_names names = {
        .rules = NULL,
        .model = NULL,
        .layout = (layout && layout[0]) ? layout : "tr",
        .variant = (variant && variant[0]) ? variant : "",
        .options = NULL,
    };
    struct xkb_keymap *km = xkb_keymap_new_from_names(st->xkb_ctx, &names, XKB_KEYMAP_COMPILE_NO_FLAGS);
    if (!km) return;
    char *str = xkb_keymap_get_as_string(km, XKB_KEYMAP_FORMAT_TEXT_V1);
    xkb_keymap_unref(km);
    if (str) {
        apply_keymap_text(st, str, strlen(str) + 1);
        free(str);
    }
}

int main(int argc, char **argv) {
    WlState st = {0};
    const char *fallback_layout = "";
    const char *fallback_variant = "";

    for (int i = 1; i < argc - 1; i++) {
        if (strcmp(argv[i], "--width") == 0) {
            st.region_w = (uint32_t)atoi(argv[++i]);
            st.cli_size_set = true;
        } else if (strcmp(argv[i], "--height") == 0) {
            st.region_h = (uint32_t)atoi(argv[++i]);
            st.cli_size_set = true;
        } else if (strcmp(argv[i], "--origin-x") == 0) {
            st.origin_x = atoi(argv[++i]);
        } else if (strcmp(argv[i], "--origin-y") == 0) {
            st.origin_y = atoi(argv[++i]);
        } else if (strcmp(argv[i], "--layout") == 0) {
            fallback_layout = argv[++i];
        } else if (strcmp(argv[i], "--variant") == 0) {
            fallback_variant = argv[++i];
        }
    }

    st.xkb_ctx = xkb_context_new(XKB_CONTEXT_NO_FLAGS);
    if (!st.xkb_ctx) {
        fprintf(stderr, "xkb_context_new failed\n");
        return 1;
    }

    st.display = wl_display_connect(NULL);
    if (!st.display) {
        fprintf(stderr, "wl_display_connect failed (WAYLAND_DISPLAY=%s)\n",
                getenv("WAYLAND_DISPLAY") ? getenv("WAYLAND_DISPLAY") : "");
        return 2;
    }

    st.registry = wl_display_get_registry(st.display);
    wl_registry_add_listener(st.registry, &registry_listener, &st);
    wl_display_roundtrip(st.display);
    wl_display_roundtrip(st.display);

    if (!st.vptr_mgr) {
        fprintf(stderr, "Compositor does not expose zwlr_virtual_pointer_manager_v1\n");
        return 3;
    }
    st.vptr = zwlr_virtual_pointer_manager_v1_create_virtual_pointer(st.vptr_mgr, st.seat);
    if (!st.vptr) {
        fprintf(stderr, "Failed to create virtual pointer\n");
        return 4;
    }

    if (st.vkbd_mgr && st.seat) {
        st.vkbd = zwp_virtual_keyboard_manager_v1_create_virtual_keyboard(st.vkbd_mgr, st.seat);
        if (st.vkbd) {
            if (st.raw_keymap && st.raw_keymap_size > 0) {
                upload_keymap_buffer(&st, st.raw_keymap, st.raw_keymap_size);
            } else {
                init_fallback_keymap(&st, fallback_layout, fallback_variant);
            }
        }
    }

    wl_display_roundtrip(st.display);

    if (st.region_w == 0) st.region_w = 1366;
    if (st.region_h == 0) st.region_h = 768;

    setvbuf(stdout, NULL, _IOLBF, 0);
    const char *layout = st.keymap ? xkb_keymap_layout_get_name(st.keymap, 0) : "unknown";
    printf("{\"ok\":true,\"ready\":true,\"backend\":\"wayland\",\"w\":%u,\"h\":%u,\"kbd\":%s,\"layout\":\"%s\"}\n",
           st.region_w, st.region_h, st.kbd_ready ? "true" : "false", layout ? layout : "unknown");

    char line[65536];
    while (fgets(line, sizeof(line), stdin) != NULL) {
        size_t len = strlen(line);
        while (len > 0 && (line[len - 1] == '\n' || line[len - 1] == '\r')) line[--len] = '\0';
        if (len == 0) continue;

        if (wl_display_get_error(st.display) != 0) {
            printf("{\"ok\":false,\"error\":\"wayland display disconnected\"}\n");
            break;
        }
        wl_display_dispatch_pending(st.display);

        if (strcmp(line, "PING") == 0) {
            printf("{\"ok\":true,\"pong\":true,\"backend\":\"wayland\",\"abs\":%s,\"kbd\":%s,\"w\":%u,\"h\":%u}\n",
                   st.vptr ? "true" : "false",
                   st.kbd_ready ? "true" : "false",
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
                if (st.vptr) {
                    uint32_t ts = now_ms();
                    zwlr_virtual_pointer_v1_axis_source(st.vptr, WL_POINTER_AXIS_SOURCE_WHEEL);
                    if (dy != 0) {
                        zwlr_virtual_pointer_v1_axis_discrete(
                            st.vptr, ts, WL_POINTER_AXIS_VERTICAL_SCROLL,
                            wl_fixed_from_double((double)dy * 15.0), dy
                        );
                    }
                    if (dx != 0) {
                        zwlr_virtual_pointer_v1_axis_discrete(
                            st.vptr, ts, WL_POINTER_AXIS_HORIZONTAL_SCROLL,
                            wl_fixed_from_double((double)dx * 15.0), dx
                        );
                    }
                    zwlr_virtual_pointer_v1_frame(st.vptr);
                    flush_wl(&st);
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
            if (sscanf(line + 9, "%127s %d", key_name, &press) == 2 && st.kbd_ready) {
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
                extra_mods |= mod;
                keys[nkeys++] = evdev;
                tok = strtok_r(NULL, "+", &saveptr);
            }
            if (!ok || nkeys == 0 || !st.kbd_ready) {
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

    if (st.vptr) zwlr_virtual_pointer_v1_destroy(st.vptr);
    if (st.vkbd) zwp_virtual_keyboard_v1_destroy(st.vkbd);
    if (st.vptr_mgr) zwlr_virtual_pointer_manager_v1_destroy(st.vptr_mgr);
    if (st.vkbd_mgr) zwp_virtual_keyboard_manager_v1_destroy(st.vkbd_mgr);
    if (st.wl_kbd) wl_keyboard_destroy(st.wl_kbd);
    if (st.seat) wl_seat_destroy(st.seat);
    if (st.registry) wl_registry_destroy(st.registry);
    if (st.display) wl_display_disconnect(st.display);
    free(st.raw_keymap);
    if (st.xkb_state) xkb_state_unref(st.xkb_state);
    if (st.keymap) xkb_keymap_unref(st.keymap);
    if (st.xkb_ctx) xkb_context_unref(st.xkb_ctx);
    return 0;
}
