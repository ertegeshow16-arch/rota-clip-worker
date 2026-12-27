# Rota Watch-to-Build sandbox: a hardened, non-root Linux workspace where Claude / ChatGPT
# agents rebuild what a tutorial shows (C++, Blender, Three.js, ffmpeg edits, Python).
#
# Build (lean, default):     docker build -t rota-sandbox docker/sandbox
# With headless Blender:     docker build --build-arg WITH_BLENDER=1 -t rota-sandbox docker/sandbox
# Without Chromium:          docker build --build-arg WITH_PLAYWRIGHT=0 -t rota-sandbox docker/sandbox
#
# The image contains NO secrets. Never pass API tokens, proxy credentials or cloud keys into it.

FROM ubuntu:24.04

ARG WITH_BLENDER=0
ARG WITH_PLAYWRIGHT=1
ARG NODE_MAJOR=22

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_BREAK_SYSTEM_PACKAGES=1 \
    LIBGL_ALWAYS_SOFTWARE=1 \
    PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright

# Base toolchain: Python 3.12 (Ubuntu 24.04 default), g++/cmake/make, ffmpeg, git, rendering libs.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates curl git unzip xz-utils \
        python3 python3-pip python3-venv \
        build-essential g++ cmake make pkg-config \
        ffmpeg \
        libgl1 libegl1 libxkbcommon0 libxi6 libxxf86vm1 libxfixes3 libxrender1 libsm6 \
    && rm -rf /var/lib/apt/lists/*

# Node.js (NodeSource) for Three.js / Vite projects.
RUN curl -fsSL "https://deb.nodesource.com/setup_${NODE_MAJOR}.x" | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && rm -rf /var/lib/apt/lists/* \
    && node --version && npm --version

# Headless Chromium via Playwright for visual verification (screenshots of Three.js / web demos).
# Obscura (Rust headless browser) can be added later, but standard Obscura builds have no WebGL,
# so Chromium is what renders WebGL/Three.js proofs.
RUN if [ "$WITH_PLAYWRIGHT" = "1" ]; then \
        pip install --no-cache-dir playwright \
        && python3 -m playwright install --with-deps chromium \
        && chmod -R a+rX /opt/ms-playwright \
        && rm -rf /var/lib/apt/lists/*; \
    fi

# Optional headless Blender (large; off by default). Uses software rendering (LIBGL_ALWAYS_SOFTWARE=1).
RUN if [ "$WITH_BLENDER" = "1" ]; then \
        apt-get update \
        && apt-get install -y --no-install-recommends blender \
        && rm -rf /var/lib/apt/lists/* \
        && blender --version | head -1; \
    fi

# Non-root user. /workspace/project is the only writable project mount.
RUN useradd --create-home --uid 10001 --shell /bin/bash builder \
    && mkdir -p /workspace/project /workspace/project/proof \
    && chown -R builder:builder /workspace

COPY --chown=builder:builder verify.sh /usr/local/bin/rota-verify
RUN chmod 755 /usr/local/bin/rota-verify

USER builder
ENV HOME=/home/builder
WORKDIR /workspace/project

CMD ["sleep", "infinity"]
