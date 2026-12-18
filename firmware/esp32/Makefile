# Host test of the CU link (lib/cu_link): make -C firmware/esp32 test
CC ?= cc

test:
	mkdir -p build
	$(CC) -std=c11 -Wall -Wextra -Werror -Ilib/cu_link tests/test_cu_link.c -o build/test_cu_link && build/test_cu_link

.PHONY: test
