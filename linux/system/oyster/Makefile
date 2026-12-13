# SPDX-License-Identifier: (GPL-2.0+ OR MIT)
# OpenOyster launcher and helpers. Built by Buildroot (package/oyster) with the target toolchain.
FONT_DIR ?= $(CURDIR)/../../../baremetal/diag/third_party/font8x8
OYSTER_BUILD_ID ?= unversioned
CFLAGS ?= -O2
WARN = -Wall -Wextra -Wno-unused-parameter -Wno-sign-compare -Wno-format-truncation
DEFS = -DOYSTER_BUILD_ID='"$(OYSTER_BUILD_ID)"'
PROGRAMS = oyster oyster-home oyster-storage hello-oyster oyster-tone oyster-padkeys oyster-fbflip

all: $(PROGRAMS)

home/atlas.h: home/embed.py home/atlas.gz
	python3 home/embed.py > $@.tmp && mv $@.tmp $@

oyster-home: home/handheld.c home/paint.c home/model.c home/home.h evdev.h home/atlas.h
	$(CC) $(CFLAGS) $(WARN) -o $@ home/handheld.c home/paint.c home/model.c $(LDFLAGS)

oyster: oyster.c evdev.h home/home.h
	$(CC) $(CFLAGS) $(WARN) $(DEFS) -I$(FONT_DIR) -o $@ $< $(LDFLAGS)

oyster-storage: oyster-storage.c
	$(CC) $(CFLAGS) $(WARN) -o $@ $< $(LDFLAGS)

# Multimedia helpers (PR #16 part 3): quiet WAV test tones for aplay, gamepad-as-keyboard for
# SDL 1.2 programs (uinput), and the page-flip test of the display driver's framebuffer.
oyster-tone: oyster-tone.c
	$(CC) $(CFLAGS) $(WARN) -o $@ $< $(LDFLAGS) -lm

oyster-padkeys: oyster-padkeys.c
	$(CC) $(CFLAGS) $(WARN) -o $@ $< $(LDFLAGS)

oyster-fbflip: oyster-fbflip.c
	$(CC) $(CFLAGS) $(WARN) -o $@ $< $(LDFLAGS)

# Sample external application for the card (openoyster/apps/hello); also a built-in test target.
hello-oyster: hello-oyster.c
	$(CC) $(CFLAGS) $(WARN) -o $@ $< $(LDFLAGS)

install: all
	install -D -m 0755 oyster-home $(DESTDIR)/usr/bin/oyster-home
	install -D -m 0644 home/OFL.txt $(DESTDIR)/usr/share/licenses/oyster-home/OFL.txt
	install -D -m 0755 oyster $(DESTDIR)/usr/bin/oyster
	install -D -m 0755 oyster-storage $(DESTDIR)/usr/bin/oyster-storage
	install -D -m 0755 oyster-tone $(DESTDIR)/usr/bin/oyster-tone
	install -D -m 0755 oyster-padkeys $(DESTDIR)/usr/bin/oyster-padkeys
	install -D -m 0755 oyster-fbflip $(DESTDIR)/usr/bin/oyster-fbflip
	install -D -m 0755 oyster-media $(DESTDIR)/usr/bin/oyster-media
	install -D -m 0755 hello-oyster $(DESTDIR)/usr/share/oyster/card/openoyster/apps/hello/hello-oyster
	install -D -m 0644 card/hello.app $(DESTDIR)/usr/share/oyster/card/openoyster/apps/hello/hello.app
	install -D -m 0755 oyster-dev $(DESTDIR)/usr/bin/oyster-dev
	install -D -m 0755 oyster-evtest $(DESTDIR)/usr/bin/oyster-evtest
	install -D -m 0755 oyster-koriki $(DESTDIR)/usr/bin/oyster-koriki
	install -d $(DESTDIR)/usr/share/oyster/apps
	install -m 0644 apps/*.app $(DESTDIR)/usr/share/oyster/apps/

clean:
	rm -f $(PROGRAMS) home/atlas.h
