################################################################################
#
# oyster: OpenOyster launcher and helpers (source in this repository)
#
################################################################################

OYSTER_VERSION = local
OYSTER_SITE = $(BR2_EXTERNAL_OPENOYSTER_PATH)/../oyster
OYSTER_SITE_METHOD = local
OYSTER_LICENSE = GPL-2.0+ OR MIT

define OYSTER_BUILD_CMDS
	$(TARGET_MAKE_ENV) $(MAKE) -C $(@D) CC="$(TARGET_CC)" CFLAGS="$(TARGET_CFLAGS)" \
		LDFLAGS="$(TARGET_LDFLAGS)" OYSTER_BUILD_ID="$(OYSTER_BUILD_ID)" \
		FONT_DIR="$(BR2_EXTERNAL_OPENOYSTER_PATH)/../../../baremetal/diag/third_party/font8x8"
endef

define OYSTER_INSTALL_TARGET_CMDS
	$(TARGET_MAKE_ENV) $(MAKE) -C $(@D) DESTDIR=$(TARGET_DIR) install
endef

$(eval $(generic-package))
