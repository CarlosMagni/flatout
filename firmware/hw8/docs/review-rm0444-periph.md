# hw8 peripheral drivers vs RM0444 / DS12992 / ES0487 (review, 2026-12-06)

Read-only review of `drivers/rails.c`, `track.c`, `controllers.c`, `sensors.c`, `uart.c`, `panel.c`,
`gpio.h`, `periph.h`, `include/board.h`, `include/hal.h` (plus `system.c` for TIM2/clock), register by
register, for bugs that would show on the first boot of a board that has never run this code.

Sources, downloaded from st.com and read as text:
- **RM0444 Rev 6** (Dec 2024), STM32G0x1 reference manual ("RM" below)
- **DS12992 Rev 4** (Jun 2025), STM32G031x4/x6/x8 datasheet ("DS")
- **ES0487 Rev 7** (Sep 2026), STM32G031/G041 errata sheet ("ES"). It was not in the brief, but two
  of its ADC entries hit this code directly.

Pin map used for the checks: `docs/hw8-pins.md` §2, §4 and the §6 block. In short: rail data PA8,
track power PB1, burst PF0, speaker PB0, sensors PD0/PD1, USART2 on PA2/PA3 AF1, throttles on
ADC 16/15/4/0, senses on ADC 10/11, one pin per key. Clock: SYSCLK = PCLK = 64 MHz from HSI16.

---

## 1. Blocking, or possibly blocking

| # | Certainty | One line |
|---|---|---|
| B1 | RM violation, ES 2.5.2 suggests benign | CFGR1.DMACFG toggled with ADEN = 1 on every probe (`track.c:154`, `:172`) |
| B2 | Erratum, wording slightly ambiguous | AWD1 single-channel on a non-first channel: the 8 A cut never trips (`track.c:118-124`) |
| B3 | Board reading, not measured | Lap sensors get a pull-down; open-collector LM339 then reads low forever (`sensors.c:121`) |

### B1. ADC_CFGR1 is rewritten while the ADC is enabled, on every back-channel probe
- **Where:** `track.c:154` (`ADC1->CFGR1 &= ~ADC_CFGR1_DMACFG` in `adc_probe_start`) and `track.c:172`
  (`|= ADC_CFGR1_DMACFG` in `adc_probe_end`). Both run inside the priority-0 TIM3 ISR, after
  `adc_stop()`, so ADEN = 1 and ADSTART = 0.
- **What the RM requires:**
  - RM 15.12.4 (ADC_CFGR1): "The software is allowed to program ADC_CFGR1 only when ADEN is cleared".
  - RM 15.3.7, the same rule, with this note: "If such a forbidden write access occurs, the ADC may
    enter an undefined state."
  - ES 2.5.2 confirms the hardware misbehaves on such a write. The side effect it documents
    (RES[1:0] reset to 00) happens to be harmless here, because RES is already 00.
- **Effect:** every word sent with `listen` makes two forbidden writes. If the ADC wedges, three
  things break at once: the throttle scan, the overcurrent watchdogs and the back channel. The
  bounded `wait_reg` loops (100 000 iterations, about 10 ms each) would then spin inside the
  priority-0 rail ISR, so rail edges and the sync burst stall. The host test cannot see this,
  because its registers are plain RAM.
- **Severity:** a spec violation that could block the ADC.
  - The RM forbids the write outright.
  - ES 2.5.2 is the more specific evidence. It describes exactly what this write does on this
    silicon, and that side effect is benign here, so the back channel most likely works as written.
  - Fix it anyway: the fix is cheap, removes the risk, and M3 depends on it.
- **Fix:** never touch CFGR1 after init. Leave DMACFG = 1 (ADC circular) permanently and make only
  the DMA one-shot for the probe. The ADC then overruns after the 9th sample, and with OVR set it
  "stops generating DMA requests" (RM 15.5.5), which is harmless. Changes:
  - Delete `track.c:154` and `track.c:172`. The probe's DMA CCR at line 158 is already non-circular.
  - Add `static volatile bool probing;`. Set it to true in `adc_probe_start` after the `probe_skip`
    test, and to false at the end of `adc_probe_end`.
  - In `track_tick`, replace the `(ADC1->CFGR1 & ADC_CFGR1_DMACFG)` test with `!probing`, because
    OVR is now expected during a probe. Re-check the flag after `adc_busy` is set (this also covers
    M4):
    ```c
    if (adc_n && !probing && (ADC1->ISR & ADC_ISR_OVR)) {
        adc_busy = true;
        __COMPILER_BARRIER();
        if (!probing)              /* a probe that started before adc_busy owns the ADC */
            adc_start();
        adc_busy = false;
    }
    ```
  - In `adc_start`, right after `adc_stop()` and before the DMA channel is enabled, drop the stale
    sample left by the probe overrun (see M3):
    ```c
    (void)ADC1->DR;                                   /* clears EOC: no stale request into adc_buf[0] */
    ADC1->ISR = ADC_ISR_OVR | ADC_ISR_EOC | ADC_ISR_EOS;
    ```
    Then remove the later `ADC1->ISR = ADC_ISR_OVR;` at line 93. Put the same two lines in
    `adc_probe_start` before its DMA is armed, at line 155, replacing the `ADC1->ISR = ADC_ISR_OVR`
    at line 159.
  - `tests/drivers/host_check.c:275` and `:279` assert the DMACFG toggle. Change them to assert
    DMACFG = 1 throughout, and the DMA CIRC bit off during the probe and on afterwards.

### B2. AWD1 in single-channel mode does not see the shunt (silicon erratum): the 8 A cut never trips
- **Where:** `track.c:118-120` and `:124`. AWD1 is set up with `AWD1EN | AWD1SGL | AWD1CH = shunt`.
  The scan is in bitmask mode, ascending.
- **What the errata sheet says:** ES 2.5.3, "Out-of-threshold value is not detected in AWD1 Single
  mode": AWD1 "does not detect that the result of a converted channel has reached the programmed
  threshold when the ADC operates in Single mode, performs a sequence of conversions, and one of
  the converted channels other than the first one is monitored". Status A/A/A, so it applies to
  every silicon revision. Workarounds: a one-channel sequence, or "configure the monitored channel
  as the first one of the sequence".
- **Effect with the hw8 map:** the scan is ch 0, 4, 10, 15, 16. The shunt (ch 10, or 11) comes third.
  Compiling the drivers with the §6 map gives CFGR1 = 0x28C02003 (AWD1CH = 10, AWD1SGL = 1) and
  CHSELR = 0x18411. So the normal limit, `BOARD_TRACK_LIMIT_MA` (8 A), may never cut. Only AWD2 at
  the hard limit (16 A, or ADC saturation) protects the rails.
  - Wording caveat: "Single mode" most naturally means AWD1SGL (the erratum title says "AWD1 Single
    mode"). It could also mean the ADC's CONT = 0 mode, which this code does not use. I could not
    rule out the first reading, and the fix costs a few lines.
  - The test board (`tests/drivers/board_mapped.h`) puts the shunt on ch 0, the first channel, so
    nothing in the repo exercises this case.
- **Severity:** blocks the feature (normal overcurrent cut).
- **Fix:** move the normal limit to AWD3, which uses a channel bitmask like AWD2 and has no erratum,
  and drop AWD1.
  ```c
  ADC1->CFGR1 = ADC_CFGR1_DMAEN | ADC_CFGR1_DMACFG | ADC_CFGR1_CONT;      /* AWD1 unused: ES0487 2.5.3 */
  ...
  if (awd) {
      ADC1->AWD3TR = ma_to_raw(BOARD_TRACK_LIMIT_MA) << ADC_AWD3TR_HT3_Pos;
      ADC1->AWD3CR = ch_bit(BOARD_SHUNT_ADC_CH);
      ADC1->AWD2TR = ma_to_raw(BOARD_TRACK_HARD_LIMIT_MA) << ADC_AWD2TR_HT2_Pos;
      ADC1->AWD2CR = ch_bit(BOARD_SHUNT_ADC_CH);
      ADC1->IER = ADC_IER_AWD3IE | ADC_IER_AWD2IE;
  }
  ```
  - In `ADC1_IRQHandler` (`track.c:188-190`) and `hal_track_power` (`track.c:227`), use `ADC_ISR_AWD3`
    in place of `ADC_ISR_AWD1`.
  - AWD3CR, like AWD2CR, may only be written with ADEN = 0 (RM 15.12.13/14). Init already does that.
  - Update the AWD1 lines of `host_check.c` (`:294`, `:304`).

### B3. Lap sensor inputs get a pull-DOWN while the board needs a pull-up: no edge ever
- **Where:** `sensors.c:121`. `BOARD_SENSOR_EDGE_FALLING ? GPIO_PULLUP : GPIO_PULLDOWN` gives
  pull-down for the expected value 0 (rising edges, idle low).
- **What the board doc says:** `hw8-pins.md` §4.4. The LM339 outputs are open-collector, "No resistor
  sits on the two output traces", and "An input with no pull-up at all would then read low
  forever: enable the internal pull-ups". The §6 block repeats "needs the internal pull-up".
- **Effect:** an open-collector output into a pull-down reads low in both states. PD0/PD1 never see a
  rising edge, and no lap is ever detected. The edge polarity is still right. The released state
  (the IR pulse) needs a pull-up whichever edge is timed.
- **Severity:** blocks the feature (lap counting). This rests on the board reading "no external
  pull-up", which is unmeasured (bip sheet step 2). If an external pull-up exists, the internal
  pull-down only fights it weakly (about 40 kΩ against it).
- **Fix:** give the pull its own knob, separate from the edge.
  - In `board.h`, add `#define BOARD_SENSOR_PULL 1   /* 1 = internal pull-up (open-collector LM339), 0 = none (external pull-up) */`.
  - In `sensors.c:121`, use `BOARD_SENSOR_PULL ? GPIO_PULLUP : GPIO_NOPULL`.
  - Use 0 if the bench finds an external pull-up to 5 V. DS Table 18 note 2: "To sustain a voltage
    higher than 4 V the internal pull-up/pull-down resistors must be disabled." PD0/PD1 are FT, so
    5 V is fine with the pulls off.
  - The idle test in `sensors_tick` (`sensors.c:95`) stays valid, because the LM339 drives the line
    low at rest.
  - Fallback if no knob is wanted: hard-code `GPIO_PULLUP`.

---

## 2. Wrong timing

### W1. Rail-sense sampling time is 19.5 cycles, not the 39.5 the comments assume
- **Where:** `track.c:40` has `#define SENSE_SMP 4u   /* SMP2 = 39.5 cycles */`. The header comment
  (`track.c:14`) says "SMP2 39.5 cycles: 3.25 us each".
- **RM:** 15.12.6, SMP2[2:0]: "100: 19.5 ADC clock cycles, 101: 39.5 ADC clock cycles". The
  disassembly confirms it: SMPR = 0x00080046, so SMP2 = 4.
- **Effect:** each conversion takes (19.5 + 12.5) / 16 MHz = 2.0 µs, not 3.25 µs. The 9 probe samples
  therefore cover the first ~18 µs of the 40 µs release instead of ~29 µs. That pushes the majority
  vote toward the moment just after release, when the rail may not have decayed yet, so a false "1"
  is more likely. V339 spreads its 9 samples over ~40-55 µs.
- **Severity:** wrong timing (back-channel bit decisions).
- **Fix:** `#define SENSE_SMP 5u` gives 39.5 cycles, 3.25 µs per sample and 29.25 µs for 9, which
  still fits `PROBE_US` 40. Code 6 would need 51.75 µs and overrun the window.

---

## 3. Minor (or risk I could not settle)

- **M1. Calibration skips RM step 4** (`track.c:114-115`).
  - RM 15.3.3, "Software calibration procedure" step 4: "The calibration factor minus one can then be
    read from bits 6:0 of the ADC_DR or ADC_CALFACT registers. The resulting calibration factor must
    be incremented by one and written back to the ADC_CALFACT register." CALFACT may be written only
    with ADEN = 1 and ADSTART = 0 (RM 15.12.3, ADCAL note).
  - Effect: about 1 LSB of offset. That is harmless for 64-count throttle steps and a 204-count
    reply threshold.
  - Fix: after ADCAL clears, `uint32_t cal = (ADC1->CALFACT & ADC_CALFACT_CALFACT) + 1u; if (cal > 0x7Fu) cal = 0x7Fu;`.
    After ADRDY and before `adc_start()`, `ADC1->CALFACT = cal;`. Averaging 8 runs (step 5) is optional.
- **M2. Channel selection is written before ADEN** (`track.c:129`).
  - RM 15.3.8 and the ISR.CCRDY note require waiting for CCRDY "before starting conversions",
    otherwise "the START bit is ignored". The RM never says whether CCRDY rises while ADEN = 0. From
    memory, ST's LL examples configure channels before enabling, so the risk is low.
  - Worst case: a 10 ms stall at boot, then an ignored ADSTART and no scan at all.
  - Cheap insurance: move `adc_channels(adc_mask)` after the ADRDY wait (`track.c:132`).
- **M3. Stale ADC sample on DMA re-arm** (`track.c:83-95`, reached from the OVR recovery in
  `track_tick`). After an overrun, EOC stays 1 and DR holds an unread sample. `adc_start` enables the
  DMA channel and then clears OVR. If the ADC's pending request is served first, that sample lands in
  `adc_buf[0]` and every slot is shifted by one until the next restart: throttles read the wrong
  socket.
  - The RM only says "The DMA transfer requests are blocked until the software clears the OVR bit"
    (15.5.5). Whether a stale EOC re-raises the request is not stated.
  - Fix: the two lines given under B1. They are mandatory once B1 is applied, because then every probe
    ends in OVR.
- **M4. Probe vs overrun-recovery race** (`track.c:211-214`, existing behaviour). `adc_busy` is set
  after the OVR test. A probe that preempts between the test and `adc_busy = true` is then killed by
  `adc_start`, and one reply is lost. It is rare, since it needs OVR already set on that tick.
  - Do not set `adc_busy` before the test: that would skip a probe on any tick.
  - Fix: re-check after setting it, as in the `track_tick` snippet under B1 (`if (!probing)` after
    `adc_busy = true`). A probe preempting before that point owns the ADC. One preempting after it
    sees `adc_busy` and skips.
- **M5. AWD interrupt storm during inrush blanking** (`track.c:186-197`). While `blank_ms != 0` and the
  shunt is over the normal limit, the AWD flag fires on every scan pass. With 5 channels at 79.5
  cycles that is every ~29 µs, at priority 1, for 8 ms. Because the EXTI handlers share priority 1,
  this jitters EXTI timestamps by a few µs (sensor bins are 64 µs wide). IER cannot be changed while
  converting (RM 15.12.2 notes), so accept it, or mask the ADC IRQ in NVIC during blanking and
  re-enable it from `track_tick`, keeping AWD2 in mind. The second option costs hard-limit coverage
  during inrush, so accepting it is reasonable.
- **M6. Speaker is bit-banged at priority 3** (`panel.c:103-127`). It jitters behind the rail, EXTI,
  ADC and UART ISRs, by a few µs at 1 kHz, which is inaudible. Not a bug. PB0 also carries TIM1_CH2N
  (AF2, DS Table 14) if a hardware tone is ever wanted. TIM3_CH3 (AF1) is taken by the rail time base.
- **M7. board.h knobs that are first-boot traps.** These are not driver bugs.
  - `BOARD_UART_INDEX 1` (`board.h:27`) contradicts the doc's USART2 on PA2/PA3 (DS Table 13: PA2
    USART2_TX AF1, PA3 USART2_RX AF1). Filling in TX/RX/AF from the doc while leaving the index at 1
    clocks USART1 while the pins drive USART2. Result: a dead UART, and since `boot.c` uses the same
    knob, a bootloader nobody can reach.
  - `BOARD_KEYS_MATRIX 1` (`board.h:55`) contradicts the doc's one pin per key. Set both together.
- **M8. PC13 lamp (hardware note).** The doc's L1 guess is PC13. DS Table 12 note 1: PC13-PC15 "must
  not be used as current sources (for example to drive a LED)", and the switch sinks only 3 mA.
  Driving 3.3 kΩ into an NPN base sources ~0.8 mA. Check it on the bench, or move L1.
- **M9. Soft and hard limits can collapse** (`track.c:56-60`). `ma_to_raw` caps both thresholds at
  0xFFE. If the shunt's full scale is below 8 A (for example 1.6 mA/LSB gives 6.5 A), AWD1/AWD3 and
  AWD2 get the same threshold and blanking stops mattering. This is a calibration note, not a register bug.

---

## 4. Checked and found correct

**DMA / DMAMUX**
- ADC request id **5**: RM Table 55, "5 ADC". The "to verify" at `track.c:38` can be removed.
- DMAMUX channel 0 feeds DMA1 channel 1: RM 11.3.2, "DMAMUX1 channels 0 to 6 are connected to DMA1
  channels 1 to 7". The G031 has 5 DMAMUX channels (Table 54).
- `RCC_AHBENR.DMA1EN` is "DMA1 and DMAMUX clock enable" (RM 5.4.x).
- CCR: 16/16-bit, MINC, CIRC, high priority, peripheral-to-memory. CPAR, CMAR and CNDTR are written
  only with EN = 0.
- ES 2.4.4 (DMAMUX CxCR with SE/SPOL) does not apply: SE = 0, SPOL = 0. ES 2.3.1 does not apply:
  GIF is never cleared.

**ADC**
- Regulator: ADVREGEN, then a delay, then ADCAL. DS Table 59 gives tADCVREG_STUP 20 µs max. The
  `n < 400` loop is ~13 cycles per pass in the disassembly, so ~80 µs at 64 MHz. OK.
- Calibration preconditions met (RM 15.3.3): ADEN = 0, AUTOFF = 0, DMAEN = 0, ADVREGEN = 1.
  DMAEN is set after calibration ("must be set after the ADC calibration phase", 15.5.5).
- CFGR2 (CKMODE = 10, PCLK/4 = 16 MHz) is written before ADEN, as required (15.12.5). 16 MHz is under
  the 35 MHz fADC max (DS Table 59, Range 1), and /4 meets the 45-55 % duty rule (15.3.5 caution).
- Enable sequence (15.3.4): clear ADRDY, set ADEN, wait ADRDY. ADEN is set with ADCAL = 0 and
  ADVREGEN = 1.
- ADSTP is written only when ADSTART = 1 (`adc_stop`). ADSTART is written with ADEN = 1 after CCRDY.
  CCRDY is cleared before each CHSELR write (ISR.CCRDY note).
- Rewriting ADVREGEN = 1 together with ADSTART/ADSTP is the same value, as ST's LL `MODIFY_REG` does.
  Writing 0 to the `rs` bits ADEN/ADSTART has no effect.
- CHSELRMOD = 0 (bitmask) is required for **ch 15 and 16**: the fully configurable mode allows "Only
  channel 0 to channel 14" (15.3.8). Ascending scan (SCANDIR = 0) matches `adc_slot`.
- Channel to pin, DS Table 12 (LQFP48): PA0 = IN0, PA4 = IN4, PB2 = IN10, PB10 = IN11, PB11 = IN15,
  PB12 = IN16. These pins reset in analog mode (MODER reset 0xEBFFFFFF port A, 0xFFFFFFFF others,
  RM 7.5.1), so no GPIO setup is needed.
- SMPR field positions: SMP1 [2:0], SMP2 [6:4], SMPSELx at bit 8 + x. SMPSEL11 = bit 19, as in the
  compiled value 0x80046.
- AWD thresholds are 12-bit, HT in [27:16]. LT = 0 means "below" never fires. AWD2CR/AWD3CR are
  channel bitmasks written with ADEN = 0. IER is written with ADSTART = 0.
- Sample times: throttles at 79.5 cycles at 16 MHz (4.97 µs), sense at 19.5 or 39.5 cycles. All are
  within DS Table 60 RAIN limits for the source impedances in hw8-pins §4 (about 9 kΩ and 0.8 kΩ).
- ES 2.5.7 (offset with VREF+ < 3 V) does not apply: VDDA = 3.3 V from IC2.

**Timers** (G031 has TIM1, TIM2, TIM3, TIM14, TIM16, TIM17, LPTIM1/2; the drivers use TIM2, 3, 14, 16)
- TIM2 is 32-bit and TIM3 16-bit (RM 22.2). PSC = 63 gives 1 MHz from TIMPCLK = PCLK = 64 MHz.
  UG loads PSC, and SR is cleared after UG (URS = 0, so UG sets UIF; UIE is never enabled on TIM2/TIM3).
- TIM3/TIM2 CC1 in frozen output-compare mode (CCMR1 = 0) still set CC1IF (RM 22.3.8). OC1PE = 0,
  so CCR1 takes effect immediately. The "late" guard (`cnt + 2`) keeps every match strictly in the
  future. ES 2.6.2 (missed consecutive compare) needs a 1-count step and does not apply.
- CC1IF is cleared rc_w0 with `SR = ~CC1IF`, at the start of the ISR, not at its tail.
- TIM14 ARR = 64e6 / 76190 - 1 = 839: 840 clocks = 13.125 µs half period, 38.095 kHz. UIF from UG
  is cleared before UIE is set.
- TIM16: PSC 63, ARR = 500000 / hz - 1 (≤ 62499 for hz ≥ 8), ARPE = 0, RCR = 0. ES 2.6.6 (TIM16/17
  clocked by SYSCLK) has no effect, because SYSCLK = PCLK.
- No one-pulse mode is used.

**EXTI** (RM 13.5)
- EXTICR at 0x60 + 4·(x-1), with an 8-bit field per line: 0 = PA … 3 = PD, 5 = PF. `pin >> 4` matches.
- RTSR1/FTSR1 for edges, IMR1 to unmask (reset 0xFFF80000: lines 0-15 masked).
- Separate RPR1/FPR1, write-1-to-clear. All three vectors (EXTI0_1, 2_3, 4_15) read and clear
  everything, which is fine.
- No SYSCFG clock is needed on G0.
- Lines with the §6 map: sensors PD0/PD1 on 0/1. Data-line candidates (PC7/PC6/PA9/PB7/PB8/PA6)
  fall on 6-9. The `EXTI_CLASH` guard catches PC7+PB7 and PC6+PA6. The panel's shared line 3
  (PB3/PD3) is polled, not EXTI.

**USART** (RM 33)
- BRR = (64e6 + 9600) / 19200 = 3333, giving 19 201.9 Bd (+0.01 %), with OVER8 = 0. BRR is written
  with UE = 0. `boot.c` resets the USART before jumping, so UE really is 0.
- Kernel clock is PCLK: CCIPR USART1SEL/USART2SEL reset value 00.
- USART2 on G031 is **BASIC** (RM Table 183): no FIFO, no PRESC. The driver uses neither, and
  RXNE/TXE sit at the same bit positions as RXFNE/TXFNF.
- RXNEIE also covers ORE, which the ISR clears through ICR. TC is cleared by the TDR write
  (`uart_flush`).

**GPIO / pins**
- AF numbers (DS Tables 13-16): PA2/PA3 USART2 = AF1, PA9/PA10 USART1 = AF1, PA8 TIM1_CH1 = AF2,
  PF0 TIM14_CH1 = AF2, PD0 TIM16_CH1 = AF2, PD1 TIM17_CH1 = AF2.
- `gpio_setup` field math (AFR[n>>3] at 4·(n&7), 2-bit PUPDR/MODER) and port addresses
  (IOPORT_BASE + 0x400·port, F = 0x50001400) are right. IOPENR bit = port index.
- The output level is set via BSRR before MODER switches to output.
- PF0 works as a plain GPIO because HSE is never enabled (`system.c` clock_init).
- PA11/PA12 are not remapped (SYSCFG_CFGR1 reset).

**NVIC / clock**
- `__NVIC_PRIO_BITS` = 2: priorities 0..3, and CMSIS shifts them.
- Every handler name matches the startup vector table. `nm` shows TIM2, TIM3, TIM14, TIM16, EXTI×3,
  ADC1 and USART1 as strong symbols. USART2 is picked automatically by the `BOARD_UART_INDEX` macro.
- PLL: HSI16 /1 ×8 /2, VCO 128 MHz, 2 flash wait states for 64 MHz.

---

## 5. Could not verify

- ES 2.5.3 wording, "Single mode" = AWD1SGL or CONT = 0 (B2). The fix removes the question.
- Whether CCRDY rises with ADEN = 0 (M2), and whether a stale EOC re-raises a DMA request after OVR
  is cleared (M3). The RM is silent on both.
- DS Table 17 (port F AF) was cut in the text extraction. It does not matter for a bit-banged PF0.
- Everything in hw8-pins.md is a photo reading. B3 and M8 rest on it.

---

## 6. Build and tests

- `make all`: OK, 0 warnings in a clean rebuild into a scratch directory. boot.bin is 2360 B (max
  8192). app.bin is 15 076 B (max 22 528). Caveat: `include/board.h` still has every pin as
  BOARD_TODO, so most driver paths compile out.
- `make drivers-test`: `drivers host check: ok`.
  - Limits: registers are mocked as RAM, so ordering rules such as B1 and M2 cannot show.
  - `board_mapped.h` puts the shunt on ch 0, the first channel, so B2 is not exercised. It also sets
    RAIL_DATA = TRACK_POWER, so the split PA8 + PB1 path is not exercised either.
- Extra check, nothing in the repo changed: compiled `drivers/*.c`, `app/*.c` and the startup code
  for ARM with the §6 map in a scratch header via `-include`. Data lines were guessed as PC7/PA9 and
  shunt calibration set to 1.6 mA/LSB.
  - Result: builds and links (15 532 B), with no warnings. The `EXTI_CLASH` guard passes.
  - Compiled register values: CFGR1 0x28C02003, SMPR 0x00080046, AWD1TR 0x0FFE0000, CHSELR mask
    0x18411.
