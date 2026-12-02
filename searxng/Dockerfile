FROM searxng/searxng@sha256:1ef964f6dcc811a60e01049717b6e526b25a1c52935350143f04e0ae291b3dbd

COPY image-adapters.patch /tmp/qqbot-image-adapters.patch
RUN cd /usr/local/searxng \
    && patch -p1 -i /tmp/qqbot-image-adapters.patch \
    && rm /tmp/qqbot-image-adapters.patch
