# Pinned compiler of the original firmware: avr-gcc 5.4.0 + Atmel patches 3.6.0.
#   docker build -t avr-gcc-5.4 firmware   (firmware/build.py does it on first use)
FROM ubuntu:18.04
# archive.ubuntu.com and security.ubuntu.com stopped answering (2026-12-01, from GitHub's runners as from
# home): the same packages, pinned versions included, from kernel.org's mirror of the Ubuntu archive
RUN sed -i -e 's#//archive.ubuntu.com/#//mirrors.edge.kernel.org/#' -e 's#//security.ubuntu.com/#//mirrors.edge.kernel.org/#' /etc/apt/sources.list \
 && apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      gcc-avr=1:5.4.0+Atmel3.6.0-1build1 binutils-avr avr-libc python3 \
 && rm -rf /var/lib/apt/lists/*
ENV LANG=C.UTF-8 PYTHONIOENCODING=utf-8
WORKDIR /fw
