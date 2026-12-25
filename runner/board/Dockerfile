# Virtual boards: Renode (MIT licence) runs a complete firmware image on a simulated microcontroller.
FROM debian:bookworm-slim
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl python3 libicu72 libgtk-3-0 && rm -rf /var/lib/apt/lists/*
RUN mkdir -p /opt/renode \
 && curl -fsSL https://github.com/renode/renode/releases/download/v1.16.0/renode-1.16.0.linux-portable-dotnet.tar.gz | tar -xz -C /opt/renode --strip-components=1 \
 && rm -rf /opt/renode/tests && apt-get purge -y curl && apt-get autoremove -y
