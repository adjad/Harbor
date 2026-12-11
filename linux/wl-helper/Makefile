# harbor-wl-helper: needs gcc (or another C11 compiler), wayland-scanner, libwayland-dev and
# wayland-protocols (Ubuntu: build-essential libwayland-dev wayland-protocols).
#   make            build $(OUT)/harbor-wl-helper
#   make check      run the escaping test (needs only a C compiler)
#   make clean
OUT ?= build
CC ?= gcc
PKG_CONFIG ?= pkg-config
WAYLAND_SCANNER ?= wayland-scanner

HERE := $(dir $(abspath $(lastword $(MAKEFILE_LIST))))
PROTO_DIR := $(shell $(PKG_CONFIG) --variable=pkgdatadir wayland-protocols 2>/dev/null)

# ext-idle-notify-v1: the system copy when it already has version 2 (get_input_idle_notification),
# else the vendored upstream copy. Ubuntu 24.04's wayland-protocols 1.34 still ships version 1.
SYS_IDLE := $(PROTO_DIR)/staging/ext-idle-notify/ext-idle-notify-v1.xml
XML_IDLE := $(shell grep -qs get_input_idle_notification '$(SYS_IDLE)' && echo '$(SYS_IDLE)' || echo '$(HERE)protocols/ext-idle-notify-v1.xml')
XML_INHIBIT := $(PROTO_DIR)/unstable/idle-inhibit/idle-inhibit-unstable-v1.xml
XML_WLR := $(HERE)protocols/wlr-foreign-toplevel-management-unstable-v1.xml

GEN := $(OUT)/gen
WARN := -std=c11 -O2 -Wall -Wextra
HARDEN := -U_FORTIFY_SOURCE -D_FORTIFY_SOURCE=2 -fstack-protector-strong -fPIE
REPRO := -ffile-prefix-map=$(HERE)=.
CFLAGS_ALL := $(WARN) $(HARDEN) $(REPRO) -I$(GEN) -I$(HERE) $(shell $(PKG_CONFIG) --cflags wayland-client 2>/dev/null)
LDFLAGS_ALL := -pie -Wl,-z,relro,-z,now -Wl,-z,noexecstack $(LDFLAGS)

PROTOS := ext-idle-notify-v1 idle-inhibit-unstable-v1 wlr-foreign-toplevel-management-unstable-v1
OBJS := $(PROTOS:%=$(GEN)/%-protocol.o)

all: $(OUT)/harbor-wl-helper

$(GEN):
	mkdir -p $(GEN)

define PROTO_RULES
$(GEN)/$(1)-client-protocol.h: $(2) | $(GEN)
	$$(WAYLAND_SCANNER) client-header $$< $$@
$(GEN)/$(1)-protocol.c: $(2) | $(GEN)
	$$(WAYLAND_SCANNER) private-code $$< $$@
endef
$(eval $(call PROTO_RULES,ext-idle-notify-v1,$(XML_IDLE)))
$(eval $(call PROTO_RULES,idle-inhibit-unstable-v1,$(XML_INHIBIT)))
$(eval $(call PROTO_RULES,wlr-foreign-toplevel-management-unstable-v1,$(XML_WLR)))

# Generated code is compiled without -Werror: its warnings are not ours to fix.
$(GEN)/%-protocol.o: $(GEN)/%-protocol.c $(GEN)/%-client-protocol.h
	$(CC) $(CFLAGS_ALL) $(CFLAGS) -c -o $@ $<

$(OUT)/harbor-wl-helper: $(HERE)harbor-wl-helper.c $(HERE)jsonesc.h $(OBJS) \
		$(PROTOS:%=$(GEN)/%-client-protocol.h)
	$(CC) $(CFLAGS_ALL) -Werror $(CFLAGS) -o $@ $(HERE)harbor-wl-helper.c $(OBJS) $(LDFLAGS_ALL) \
		$(shell $(PKG_CONFIG) --libs wayland-client 2>/dev/null || echo -lwayland-client)

$(OUT)/test_jsonesc: $(HERE)test_jsonesc.c $(HERE)jsonesc.h
	mkdir -p $(OUT)
	$(CC) $(WARN) -Werror -I$(HERE) -o $@ $<

check: $(OUT)/test_jsonesc
	$(OUT)/test_jsonesc

clean:
	rm -rf $(OUT)

.PHONY: all check clean
