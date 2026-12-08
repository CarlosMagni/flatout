# hw8 firmware (STM32G031): bootloader boot/ at 0x08000000, app at 0x08002000 (include/image.h).
#   make               build/boot.bin, build/app.bin (header patched), build/app.HMF, sizes
#   make combined      build/full.bin = boot + app, for the first SWD flash of a new board
#   make test          CU logic on the PC
#   make drivers-test  driver logic on the PC (tests/drivers/host_check.c, mocked registers)
#   make boot-test     bootloader logic on the PC, end to end (boot/test_e2e.py)
#   make BOARD_MAPPED=1   refuse any BOARD_TODO pin (make clean first when switching)

CROSS ?= arm-none-eabi-
CC := $(CROSS)gcc
OBJCOPY := $(CROSS)objcopy
SIZE := $(CROSS)size
HOSTCC ?= cc
PYTHON ?= python3
BOARD_MAPPED ?= 0
B := build

CFLAGS := -mcpu=cortex-m0plus -mthumb -Os -ffunction-sections -fdata-sections -ffreestanding \
	-fno-tree-loop-distribute-patterns -Wall -Wextra -std=c11 -DSTM32G031xx -MMD -MP \
	-Iinclude -Idrivers -Iapp -Istartup \
	-isystem third_party/cmsis_device_g0 -isystem third_party/cmsis_core
ifeq ($(BOARD_MAPPED),1)
CFLAGS += -DBOARD_MAPPED
endif
LDFLAGS := -mcpu=cortex-m0plus -mthumb -nostdlib -Wl,--gc-sections -Wl,--no-warn-rwx-segments -Llink

APP_SRC := $(wildcard app/*.c) $(wildcard drivers/*.c) startup/startup.c
BOOT_SRC := $(filter-out boot/test_%.c,$(wildcard boot/*.c)) startup/startup.c
APP_OBJ := $(APP_SRC:%.c=$(B)/app/%.o)
BOOT_OBJ := $(BOOT_SRC:%.c=$(B)/boot/%.o)

.PHONY: all combined test drivers-test boot-test clean

all: $(B)/boot.bin $(B)/app.HMF
	@$(SIZE) $(B)/app.elf
	@echo "app.bin  $$(wc -c < $(B)/app.bin | tr -d ' ') bytes (max 22528: fits G031C6 and C8, the last flash page holds the settings)"

combined: $(B)/full.bin

$(B)/app/%.o: %.c
	@mkdir -p $(@D)
	$(CC) $(CFLAGS) -c $< -o $@

$(B)/boot/%.o: %.c
	@mkdir -p $(@D)
	$(CC) $(CFLAGS) -c $< -o $@

$(B)/boot.elf: $(BOOT_OBJ) link/boot.ld link/sections.ld
	$(CC) $(LDFLAGS) -Tboot.ld -Wl,-Map,$(B)/boot.map $(BOOT_OBJ) -lgcc -o $@

$(B)/app.elf: $(APP_OBJ) link/app.ld link/sections.ld
	$(CC) $(LDFLAGS) -Tapp.ld -Wl,-Map,$(B)/app.map $(APP_OBJ) -lgcc -o $@

$(B)/boot.bin: $(B)/boot.elf
	$(OBJCOPY) -O binary $< $@
	@$(SIZE) $<
	@echo "boot.bin $$(wc -c < $@ | tr -d ' ') bytes (max 8192)"

$(B)/app.raw.bin: $(B)/app.elf
	$(OBJCOPY) -O binary $< $@

# writes app.bin (header patched), app.hex (real addresses) and app.HMF
$(B)/app.HMF: $(B)/app.raw.bin tools/make_image.py include/image.h
	$(PYTHON) tools/make_image.py $< $(B)/app

$(B)/app.bin $(B)/app.hex: $(B)/app.HMF ;

$(B)/full.bin: $(B)/boot.bin $(B)/app.bin
	$(PYTHON) -c 'import sys; b, a = (open(f, "rb").read() for f in sys.argv[1:3]); \
		open(sys.argv[3], "wb").write(b.ljust(0x2000, b"\xff") + a)' $^ $@
	@echo "$@: boot + app at 0x08002000, flash at 0x08000000"

test:
	@mkdir -p $(B)
	$(HOSTCC) -std=c11 -Wall -Wextra -Werror -Iinclude -Iapp $(filter-out app/main.c,$(wildcard app/*.c)) tests/test_app.c -o $(B)/test_app && $(B)/test_app
	@if [ -x ../../.venv/bin/python ]; then $(abspath ../../.venv/bin/python) tests/racelab_check.py $(B)/test_app; \
	else echo "RaceLab check skipped (no ../../.venv)"; fi

drivers-test:
	@mkdir -p $(B)
	$(HOSTCC) -std=c11 -Wall -Wextra -Wno-unused-function -Wno-pointer-to-int-cast -Wno-int-to-pointer-cast -DSTM32G031xx -Iinclude -Idrivers -isystem third_party/cmsis_device_g0 -isystem third_party/cmsis_core -include tests/drivers/board_mapped.h tests/drivers/host_check.c -o $(B)/drivers_host && $(B)/drivers_host

boot-test:
	@mkdir -p $(B)
	$(HOSTCC) -std=c11 -Wall -Wextra -Werror -Iinclude -Iboot boot/hexline.c boot/test_host.c -o $(B)/boot_host
	$(PYTHON) boot/test_e2e.py $(B)/boot_host $(B)

clean:
	rm -rf $(B)

-include $(APP_OBJ:.o=.d) $(BOOT_OBJ:.o=.d)

# ---- pin finder: standalone diagnostic image at 0x08000000, no bootloader (pinfinder/README.md) ----
#   make pinfinder        build/pinfinder.elf, .bin, .map; options: PINFINDER_FLAGS='-DPF_UART ...'
#   make pinfinder-test   pin setup and change ring on the PC (fake ports), host script self-test
# Always rebuilt from scratch, so a change of PINFINDER_FLAGS takes effect.
PF_SRC := pinfinder/core.c pinfinder/main.c startup/startup.c
PF_HOST := $(HOSTCC) -std=c11 -Wall -Wextra -Werror -DSTM32G031xx -Ipinfinder \
	-isystem third_party/cmsis_device_g0 -isystem third_party/cmsis_core pinfinder/core.c pinfinder/test_host.c

.PHONY: pinfinder pinfinder-test

pinfinder:
	@mkdir -p $(B)
	$(CC) $(filter-out -MMD -MP,$(CFLAGS)) -Ipinfinder $(PINFINDER_FLAGS) $(LDFLAGS) -Tpinfinder/pinfinder.ld \
		-Wl,-Map,$(B)/pinfinder.map $(PF_SRC) -lgcc -o $(B)/pinfinder.elf
	$(OBJCOPY) -O binary $(B)/pinfinder.elf $(B)/pinfinder.bin
	@$(SIZE) $(B)/pinfinder.elf
	@echo "pinfinder.bin $$(wc -c < $(B)/pinfinder.bin | tr -d ' ') bytes at 0x08000000; structure pf at 0x$$($(CROSS)nm $(B)/pinfinder.elf | awk '$$3 == "pf" { print $$1 }')"

pinfinder-test:
	@mkdir -p $(B)
	$(PF_HOST) -o $(B)/pinfinder_host && $(B)/pinfinder_host
	$(PF_HOST) -DPF_UART -DPF_PANEL_PULLUPS -DPF_SENSOR_PULLUPS -o $(B)/pinfinder_host_opts && $(B)/pinfinder_host_opts
	$(PYTHON) tools/pinfinder.py --selftest
