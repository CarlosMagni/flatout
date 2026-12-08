# simavr v1.8 (pinned tarball, SHA-256 checked) + simavr.patch + the CU harness.
#   docker build -t flatout-cu-emu firmware/emu      (emu.py builds it on first use)
#   docker run --rm -i -v "$PWD/firmware/build:/fw:ro" flatout-cu-emu /fw/v339-stock.bin
FROM debian:bookworm-slim
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      build-essential ca-certificates curl libelf-dev patch pkg-config \
 && rm -rf /var/lib/apt/lists/*
ARG SIMAVR_TAG=1.8
ARG SIMAVR_SHA256=51e2682d23fb4843191ee81dadcb5488fa6194553a108bbd6e60e8b1260269d6
WORKDIR /src
COPY simavr.patch ./
RUN curl -fsSL -o simavr.tar.gz https://codeload.github.com/buserror/simavr/tar.gz/refs/tags/v$SIMAVR_TAG \
 && echo "$SIMAVR_SHA256  simavr.tar.gz" | sha256sum -c - \
 && tar xzf simavr.tar.gz && mv simavr-$SIMAVR_TAG simavr \
 && patch -d simavr -p1 < simavr.patch \
 && make -C simavr/simavr RELEASE=1 libsimavr >/dev/null
COPY cu_emu.c ./
RUN gcc -O2 -Wall -o /usr/local/bin/cu_emu cu_emu.c -Isimavr/simavr/sim -Isimavr/simavr \
      simavr/simavr/obj-*/libsimavr.a -lelf -lm
ENTRYPOINT ["/usr/local/bin/cu_emu"]
