FROM gcc:13-bookworm AS build

WORKDIR /src
COPY Makefile /src/Makefile
COPY src /src/src
COPY tests /src/tests
COPY configs /src/configs
RUN make clean >/dev/null 2>&1 || true
# RUN make
RUN make LDFLAGS="-static-libstdc++ -static-libgcc"

FROM debian:bookworm-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates libstdc++6 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY --from=build /src/kumo_experiment /app/kumo_experiment
COPY --from=build /src/configs /app/configs
RUN mkdir -p /app/results

CMD ["./kumo_experiment", "configs/smoke.cfg"]
