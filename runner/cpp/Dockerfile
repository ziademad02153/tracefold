# Host test toolchain for C/C++ firmware: compilers, sanitizers, coverage, static analysis
# and the Unity, FFF and GoogleTest frameworks. Project code is mounted read-only at run time.
FROM debian:bookworm-slim
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      build-essential g++ gdb cmake make python3 gcovr cppcheck \
      libgtest-dev libgmock-dev avr-libc ca-certificates curl \
 && rm -rf /var/lib/apt/lists/*
ARG UNITY_REF=v2.6.0
ARG FFF_REF=v1.1
RUN mkdir -p /opt/tracefold/unity /opt/tracefold/fff \
 && for f in unity.c unity.h unity_internals.h; do \
      curl -fsSL "https://raw.githubusercontent.com/ThrowTheSwitch/Unity/${UNITY_REF}/src/$f" -o /opt/tracefold/unity/$f; done \
 && curl -fsSL "https://raw.githubusercontent.com/meekrosoft/fff/${FFF_REF}/fff.h" -o /opt/tracefold/fff/fff.h \
 && apt-get purge -y curl && apt-get autoremove -y
RUN useradd -r -u 65534 -o -M tracefold || true
WORKDIR /tmp
