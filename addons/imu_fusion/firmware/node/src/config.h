// All compile-time settings of the car node. Override any of them with -D... in platformio.ini.
#pragma once

#ifndef NODE_ID
#define NODE_ID 8          // 1..8, first number only (kept in flash): 8 = no car yet, RaceLab's Devices panel
                           // shows a new device to number; -DNODE_ID=3 to give it its number at the USB flash
#endif
#ifndef PIN_SDA
#define PIN_SDA 8
#endif
#ifndef PIN_SCL
#define PIN_SCL 9
#endif
#ifndef MPU_ADDR
#define MPU_ADDR 0x68      // 0x68 (AD0 low) or 0x69 (AD0 high)
#endif

// Car axes: x forward, y left, z up. CAR_AXIS[i] = which chip axis (0=X,1=Y,2=Z) feeds car axis i,
// CAR_SIGN[i] = +1 or -1. Same remap for accel and gyro. Default: chip mounted flat, chip X forward,
// chip Y left, chip Z up. Right-handed in, right-handed out: keep det(remap) = +1.
#ifndef CAR_AXIS
#define CAR_AXIS {0, 1, 2}
#endif
#ifndef CAR_SIGN
#define CAR_SIGN {1, 1, 1}
#endif

// Transport: 1 = ESP-NOW to the receiver, 2 = BLE notify, 3 = both.
#define TR_ESPNOW 1
#define TR_BLE 2
#ifndef TRANSPORT
#define TRANSPORT TR_ESPNOW
#endif
#ifndef WIFI_CHANNEL
#define WIFI_CHANNEL 1     // must equal the receiver's
#endif
#ifndef TX_POWER_QDBM
#define TX_POWER_QDBM 34   // WiFi TX power in 0.25 dBm (34 = 8.5 dBm): plenty for a track, saves battery
#endif

// Each ESP-NOW packet also carries this many earlier samples (0..3, 14 bytes each; imu_link.h): a lost packet costs
// nothing while one of the next ones gets through. 0 = the 20-byte packet of before, which a hub that does not know
// the longer ones still takes: build with -DIMU_REDUNDANCY=0 for such a hub.
#ifndef IMU_REDUNDANCY
#define IMU_REDUNDANCY 2
#endif

// The sensor is read at 500 Hz and each packet carries the mean of 5 readings: 100 Hz of clean raw data
// (no aliasing of the motor and wheel vibrations, barely smoothed). The fusion filters per car from there.
#define READ_PERIOD_US 2000     // 500 Hz
#define READS_PER_PACKET 5      // -> 100 Hz packets

// 1: a last-resort watchdog as well (main.cpp, "the guard"; env node_guard): a chip that hangs restarts after 0.5 s, not 9.
#ifndef GUARD
#define GUARD 0
#endif

static_assert(NODE_ID >= 1 && NODE_ID <= 8, "NODE_ID must be 1..8");
static_assert(IMU_REDUNDANCY >= 0 && IMU_REDUNDANCY <= 3, "IMU_REDUNDANCY must be 0..3");
