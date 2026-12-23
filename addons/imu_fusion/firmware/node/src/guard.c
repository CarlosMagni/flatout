// The guard's hardware (main.cpp, "the guard"; -DGUARD=1): the RTC watchdog, by the SDK's HAL. In C: that header is not C++.
#if GUARD
#include <hal/wdt_hal.h>
#include <soc/rtc.h>

static wdt_hal_context_t wdt;

void guardStop(void) { wdt_hal_init(&wdt, WDT_RWDT, 0, false); }  // all its stages cleared, not running

// Feeds it, and starts it the first time. Its first stage ends after 0.5 s: a system reset, or nothing if `wide`; the
// second one is a system reset 9.5 s later. Only what the first one does ever changes, never a time: the watchdog counts
// on a slow clock of its own (7 us a tick), and a limit that moves while it is being compared could fire it.
void guardFeed(bool wide) {
  const uint32_t ms = rtc_clk_slow_freq_get_hz() / 1000;
  wdt_hal_write_protect_disable(&wdt);
  wdt_hal_feed(&wdt);
  wdt_hal_config_stage(&wdt, WDT_STAGE0, 500 * ms, wide ? WDT_STAGE_ACTION_OFF : WDT_STAGE_ACTION_RESET_SYSTEM);
  wdt_hal_config_stage(&wdt, WDT_STAGE1, 9500 * ms, WDT_STAGE_ACTION_RESET_SYSTEM);
  wdt_hal_enable(&wdt);
  wdt_hal_write_protect_enable(&wdt);
}
#endif
