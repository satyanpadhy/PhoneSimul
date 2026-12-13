# PhoneSimul headless image: PJSIP (tuned for load) + the CLI. No GUI, runs as non-root.
#   docker build -t phonesimul .
#   docker run --rm --network host -v "$PWD:/work" -e PHONESIMUL_PASSWORD phonesimul \
#       -c configs/my.yaml scenario scenarios/
ARG PYTHON_VERSION=3.12
ARG PJSIP_VERSION=2.15.1

FROM python:${PYTHON_VERSION}-slim AS build
ARG PJSIP_VERSION
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential git swig libssl-dev pkg-config ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /build
COPY scripts/config_site.h /build/config_site.h
# epoll: no FD_SETSIZE (1024) socket limit (see config_site.h). Python module: only the SWIG step
# (-c++ -threads) comes from PJSIP's Makefile; plain `make` would run setup.py with the image's
# Python, which has no setuptools since 3.12, so pip wheel (bringing its own) builds the module.
RUN git clone --depth 1 --branch ${PJSIP_VERSION} https://github.com/pjsip/pjproject.git \
    && cp /build/config_site.h pjproject/pjlib/include/pj/config_site.h \
    && cd pjproject \
    && CFLAGS="-fPIC -O2 -DPHONESIMUL_EPOLL=1" CXXFLAGS="-fPIC -O2 -DPHONESIMUL_EPOLL=1" \
         ./configure --prefix=/opt/pjsip --enable-shared --disable-video \
         --disable-sound --disable-libwebrtc --with-openssl --enable-epoll \
    && make dep && make -j"$(nproc)" && make install \
    && cd pjsip-apps/src/swig/python \
    && make pjsua2_wrap.cpp \
    && pip wheel --no-deps -w /wheels .
COPY pyproject.toml README.md LICENSE /src/
COPY src /src/src
RUN pip wheel --no-deps -w /wheels /src

FROM python:${PYTHON_VERSION}-slim
RUN apt-get update && apt-get install -y --no-install-recommends libssl3 ca-certificates tini \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 phonesimul
COPY --from=build /opt/pjsip /opt/pjsip
COPY --from=build /wheels /wheels
ENV LD_LIBRARY_PATH=/opt/pjsip/lib \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
RUN pip install --no-cache-dir /wheels/*.whl && rm -rf /wheels \
    && python -c "import pjsua2" && phonesimul version
COPY --chown=phonesimul configs /opt/phonesimul/configs
COPY --chown=phonesimul scenarios /opt/phonesimul/scenarios
COPY --chown=phonesimul profiles /opt/phonesimul/profiles
USER phonesimul
WORKDIR /work
# tini forwards SIGTERM so `docker stop` hangs up calls and unregisters cleanly
ENTRYPOINT ["tini", "--", "phonesimul"]
CMD ["--help"]
