CC ?= gcc
CFLAGS ?= -O2 -Wall -Wextra -std=gnu11
EI_PKG_FLAGS := $(shell pkg-config --cflags --libs libei-1.0 xkbcommon)
WL_PKG_FLAGS := $(shell pkg-config --cflags --libs wayland-client xkbcommon) -lm
PROTO_DIR := src/protocols
GEN_DIR := src/gen

WL_GEN_SRCS := $(GEN_DIR)/wlr-virtual-pointer-unstable-v1-protocol.c $(GEN_DIR)/virtual-keyboard-unstable-v1-protocol.c
WL_GEN_HDRS := $(GEN_DIR)/wlr-virtual-pointer-unstable-v1-client-protocol.h $(GEN_DIR)/virtual-keyboard-unstable-v1-client-protocol.h

.PHONY: all clean

all: bin/bluecursor-ei bin/bluecursor-wl

bin/bluecursor-ei: src/ei_helper.c
	@mkdir -p bin
	$(CC) $(CFLAGS) $< -o $@ $(EI_PKG_FLAGS)

$(GEN_DIR)/%-client-protocol.h: $(PROTO_DIR)/%.xml
	@mkdir -p $(GEN_DIR)
	wayland-scanner client-header $< $@

$(GEN_DIR)/%-protocol.c: $(PROTO_DIR)/%.xml
	@mkdir -p $(GEN_DIR)
	wayland-scanner private-code $< $@

bin/bluecursor-wl: src/wl_helper.c $(WL_GEN_HDRS) $(WL_GEN_SRCS)
	@mkdir -p bin
	$(CC) $(CFLAGS) -I$(GEN_DIR) src/wl_helper.c $(WL_GEN_SRCS) -o $@ $(WL_PKG_FLAGS)

clean:
	rm -rf bin/bluecursor-ei bin/bluecursor-wl $(GEN_DIR)
