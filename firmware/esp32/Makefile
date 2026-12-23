# Host tests of the plain-C radio libraries (lib/cu_link, lib/imu_link) and of the car node's software I2C
# (addons/imu_fusion/firmware/node/src/soft_i2c.h): make -C firmware/esp32 test
CC ?= cc
CXX ?= c++
CFLAGS = -std=c11 -Wall -Wextra -Werror -Ilib/cu_link -Ilib/imu_link
TESTS = test_cu_link test_cu_journal test_imu_link

test:
	mkdir -p build
	for t in $(TESTS); do $(CC) $(CFLAGS) tests/$$t.c -o build/$$t && build/$$t || exit 1; done
	$(CC) $(CFLAGS) -fsyntax-only tests/host_shim.c
	$(CXX) -std=c++11 -O2 -Wall -Wextra -Werror tests/test_soft_i2c.cpp -o build/test_soft_i2c && build/test_soft_i2c

.PHONY: test
