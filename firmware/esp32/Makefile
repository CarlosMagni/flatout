# Host tests of the plain-C radio libraries (lib/cu_link, lib/imu_link): make -C firmware/esp32 test
CC ?= cc
CFLAGS = -std=c11 -Wall -Wextra -Werror -Ilib/cu_link -Ilib/imu_link
TESTS = test_cu_link test_cu_journal test_imu_link

test:
	mkdir -p build
	for t in $(TESTS); do $(CC) $(CFLAGS) tests/$$t.c -o build/$$t && build/$$t || exit 1; done
	$(CC) $(CFLAGS) -fsyntax-only tests/host_shim.c

.PHONY: test
