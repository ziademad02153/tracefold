# C/C++ firmware on the host: an open-source home appliance

Date: 2026-12-09 · Provider `c-host` · Depth: Quick · Same models as the [first measurement](firmware-host-2026-12-03.md)

## What was run

[CleverCoffee](https://github.com/rancilio-pid/clevercoffee) (commit `23fae2b`), open-source firmware that turns an espresso machine into a temperature-controlled one: an ESP32, PlatformIO, C++ classes, 13 third-party libraries (ArduinoJson, NimBLE, HX711, Dallas temperature sensors, web server, MQTT and others). Its libraries were placed in `.pio/libdeps` the way PlatformIO installs them. Tracefold was given the folder and ran every step a user runs: detection, host build, test writing with self-check, run, protection score.

Five files that hold the machine's logic were selected: settings and their limits (`ParameterRegistry.cpp`), the timer (`Timer.cpp`), the heater relay (`Relay.cpp`), the temperature sensor (`TempSensorTSIC.cpp`) and the scale (`HX711Scale.cpp`).

The STM32 sample from the first measurement and the open-source GPS parser [lwgps](https://github.com/MaJerle/lwgps) were run again with the same fixes.

## Results

| | CleverCoffee, first run | CleverCoffee, after the fixes below |
|---|---|---|
| Host preparation | did not finish in 10 minutes | **about 1 minute**; 11 of 13 files build |
| Files that got tests | 2 of 5 | **4 of 5** |
| Tests kept | 11 | **37** |
| False failures | 0 | **0** |
| Line coverage of the tested files | 70% | **99%** |
| Protection score (planted bugs caught) | 47% (7 of 15) | **71% (29 of 41)** |

One test was removed with a reason that a person can check: it expected the timer to wait one full interval before its first call, while the timer is built to fire at once (`next_ = millis()` when it is created). The removal was correct, and no false bug was reported.

| | STM32 sample | lwgps |
|---|---|---|
| Tests kept | 23 | 5 |
| False failures | 0 | 0 |
| Planted bugs caught | **2 of 2**, both judged code bugs with high confidence, quoting the documented rule | none planted |
| Line coverage | 89% | 40% |
| Protection score | **74%** | 4% |

## What was fixed to get there

- **Preparation was slow on Windows.** Every header lookup on a project folder shared from Windows into Docker took about 1 ms, 200 times slower than inside the container, and a file with about 95 include folders spent a minute on lookups alone. The project now travels into the container as one archive, kept for later runs, and is unpacked into memory. Files are also built in parallel, and all missing headers of a file are found in one pass.
- **The Arduino/ESP32 stand-in grew to what appliance firmware uses:** files in flash memory (LittleFS, SPIFFS, SD) kept in memory so tests can read what the firmware saved, over-the-air updates with their callbacks, `Printable`, `WiFiServer::hasClient`, and `Arduino.h` placed first in every C++ file as the real build does.
- **Fakes for C++ code.** Global variables of a C++ file are declared the C++ way, `const` globals from other files get a value, and printf-style functions (`Logger::logf(..., ...)`) are faked with their fixed arguments recorded.
- **The model was told how C++ fakes work.** It used to invent C-style names (`ZACwire_fake`) for C++ classes. The instructions now explain `tf::returns`, `tf::calls` and `tf::arg` and say never to write mock classes.
- **One bad test no longer loses a whole file.** A test that calls something private to the module fails at link time; the linker message names the test's line, so only that test is removed. A scenario name written as a sentence is turned into a name instead of rejecting the file.
- **Thin first drafts are completed.** At Quick depth, when the first tests reach less than half of a file, Tracefold also asks for tests for the lines that were never run.
- **Tests set up wrong are corrected, not shown as failures.** A failure the judge is sure comes from the test's own setup (for example a fake left at zero) is now corrected even when no documented rule applies.

## Still open

- **`ParameterRegistry.cpp`** got no tests: the model keeps writing a mock subclass of the configuration class instead of using the fakes, and the file does not compile. It is reported with the compiler message.
- **`main.cpp` and the Bluetooth scale do not build on the host.** The first is a 1,700-line sketch that ties WiFi, MQTT and the display together; the second needs the internals of the NimBLE Bluetooth stack. Neither is a good target for unit tests.
- **lwgps stays weak.** It parses NMEA satellite messages, and the model has trouble building valid messages with checksums for it. Tests for its limits and unreached lines are written but most do not compile.
- **Time counters on 32-bit chips.** On the PC `unsigned long` is 64 bits; on an ESP32 or STM32 it is 32 bits. A test cannot show `millis()` wrapping around after 49 days, and CleverCoffee's timer compares `millis() >= next_`, which misbehaves at that point. Building tests in 32-bit mode needs a change to the toolchain image and the memory checker.
- Results vary from run to run with the same model. Step 2.2 is accepted only on a real company firmware module (see the [roadmap](../roadmap.md)).
