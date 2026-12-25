# Host test toolchain for C/C++ firmware: compilers, sanitizers, coverage, static analysis
# and the Unity, FFF and GoogleTest frameworks. Project code is mounted read-only at run time.
FROM debian:bookworm-slim AS chip16
# Texas Instruments' GCC for a 16-bit processor, with its instruction simulator: repeats tests with 2-byte int.
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl bzip2 && rm -rf /var/lib/apt/lists/*
RUN curl -fsSL https://dr-download.ti.com/software-development/ide-configuration-compiler-or-debugger/MD-LlCjWuAbzH/9.3.1.2/msp430-gcc-9.3.1.11_linux64.tar.bz2 -o /tmp/chip16.tar.bz2 \
 && mkdir -p /opt/chip16 && tar -xjf /tmp/chip16.tar.bz2 -C /opt/chip16 --strip-components=1 && cd /opt/chip16 \
 && rm -rf share bin/*gdb* bin/*c++ bin/*g++ libexec/gcc/msp430-elf/*/cc1plus libexec/gcc/msp430-elf/*/lto* msp430-elf/include/c++ && find . -name '*stdc++*' -delete \
 && (find . -type f -perm -u+x -exec strip -s {} + 2>/dev/null || true)

FROM debian:bookworm-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      build-essential g++ gdb cmake make python3 gcovr cppcheck \
      gcc-multilib g++-multilib gcc-12-plugin-dev \
      libgtest-dev libgmock-dev avr-libc ca-certificates curl \
 && rm -rf /var/lib/apt/lists/*
ARG UNITY_REF=v2.6.0
ARG FFF_REF=v1.1
RUN mkdir -p /opt/tracefold/unity /opt/tracefold/fff \
 && for f in unity.c unity.h unity_internals.h; do \
      curl -fsSL "https://raw.githubusercontent.com/ThrowTheSwitch/Unity/${UNITY_REF}/src/$f" -o /opt/tracefold/unity/$f; done \
 && curl -fsSL "https://raw.githubusercontent.com/meekrosoft/fff/${FFF_REF}/fff.h" -o /opt/tracefold/fff/fff.h \
 && apt-get purge -y curl && apt-get autoremove -y
# GoogleTest for 32-bit builds (int, long and pointers of 4 bytes, as on 32-bit microcontrollers).
RUN cmake -S /usr/src/googletest -B /tmp/gtest32 -DCMAKE_C_FLAGS=-m32 -DCMAKE_CXX_FLAGS=-m32 -DBUILD_GMOCK=ON \
 && cmake --build /tmp/gtest32 -j4 \
 && mkdir -p /opt/tracefold/gtest32 && cp /tmp/gtest32/lib/*.a /opt/tracefold/gtest32/ && rm -rf /tmp/gtest32
# Compiler plugin: registers at low addresses and inline assembly of other chips.
COPY tf_chip_plugin.cc /tmp/tf_chip_plugin.cc
RUN g++ -shared -fPIC -fno-rtti -O2 -I"$(gcc -print-file-name=plugin)/include" /tmp/tf_chip_plugin.cc -o /opt/tracefold/tf_chip_plugin.so && rm /tmp/tf_chip_plugin.cc
RUN useradd -r -u 65534 -o -M tracefold || true
COPY --from=chip16 /opt/chip16 /opt/tracefold/chip16
WORKDIR /tmp
