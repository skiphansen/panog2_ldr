.PHONY: help build_all prog_fpga clean_all start_console run load reset release

INIT_APP := fw/pano_ldr

# Bitstream from the ISE build (BIT_FILE in pano/make/ise.mk)
BIT_FILE := fpga/build/fpga_routed.bit

help:
	@echo "Usage:"
	@echo "   REV A or B Pano (xc6slx150):"
	@echo "      make load      - load bit stream directly into FPGA"
	@echo "      make prog_fpga - program SPI flash"
	@echo "      make build_all - rebuild bitstream from sources (optional)"
	@echo
	@echo "   REV C Pano (xc6slx100):"
	@echo "      make PLATFORM=pano-g2-c load"
	@echo "      ..."
	@echo
	@echo "   make start_console (bit stream must be loaded)"
	@echo
	@echo "   make release - clean and rebuild both revs, copy the bitstreams to"
	@echo "                  prebuilt/pano-g2.bit and prebuilt/pano-g2-c.bit, and"
	@echo "                  make the patched installers (prebuilt/install_rev_b/c)"
	@echo
	@echo "   other make targets: build_all, clean_all, run"
	@echo
	@echo "   Set V=1 for verbose builds"
	@echo "   Optional: Set PROG_FPGA_OFFSET for prog_fpga to override default address"

     
build_all:
	make -C $(INIT_APP) init_image
	make -C fpga

prog_fpga:
	make -C fpga prog_fpga

clean_all:
	make -C $(INIT_APP) clean
	make -C fpga clean

start_console:
	make -C $(INIT_APP) start_console

run:
	make -C $(INIT_APP) run

load:
	make -C $(INIT_APP) load

reset:
	make -C fpga reset

# Clean and rebuild both revs (they share fpga/build/), copy each bitstream
# into prebuilt/, then make the patched installers.
# mak_install_progs.sh uses paths relative to prebuilt/ and bash syntax.
release:
	$(MAKE) PLATFORM=pano-g2 clean_all
	$(MAKE) PLATFORM=pano-g2 build_all
	cp $(BIT_FILE) prebuilt/pano-g2.bit
	$(MAKE) PLATFORM=pano-g2-c clean_all
	$(MAKE) PLATFORM=pano-g2-c build_all
	cp $(BIT_FILE) prebuilt/pano-g2-c.bit
	cd prebuilt && bash ./mak_install_progs.sh


