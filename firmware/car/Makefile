# The program of a flashed car (README.md). sdcc for the chip, cc for the tests, ucsim_stm8 (comes with sdcc) for `sim`.
#   make        build/car.ihx, and what it takes of the chip
#   make test   car.c on this computer, with the words of the real CU code (CU=another/firmware/hw8 for another one's)
#   make sim    build/car.ihx itself in a simulated chip: same orders, time and stack

B := build
CU := ../hw8
SDCC := sdcc -mstm8 --std-c11 --opt-code-size
CU_SRC := $(filter-out $(CU)/app/main.c,$(wildcard $(CU)/app/*.c))

$(B)/car.ihx: stm8.c car.c car.h Makefile
	@mkdir -p $(B)
	$(SDCC) -c stm8.c -o $(B)/
	$(SDCC) -c car.c -o $(B)/
	$(SDCC) $(B)/stm8.rel $(B)/car.rel -o $@
	@awk '/^(HOME|GSINIT|CONST|CODE) .*bytes/ { f += $$5 } /^DATA .*bytes/ { r += $$5 } \
		END { printf "flash %d of 8192 bytes, RAM %d of 1024 and the stack\n", f, r }' $(B)/car.map

$(B)/test_car: car.c car.h tests/test_car.c tests/words.c $(CU_SRC) $(CU)/tests/test_app.c $(wildcard $(CU)/*/*.h)
	@mkdir -p $(B)
	$(CC) -std=c11 -O2 -Wall -Wextra -Werror -I. -I$(CU) -I$(CU)/include -I$(CU)/app car.c tests/test_car.c tests/words.c \
		$(CU_SRC) -lm -o $@

test: $(B)/test_car
	$(B)/test_car

sim: $(B)/test_car $(B)/car.ihx
	python3 tests/sim.py $(B)

clean:
	rm -rf $(B)

.PHONY: test sim clean
