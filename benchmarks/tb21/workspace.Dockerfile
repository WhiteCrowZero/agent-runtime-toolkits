# Build only trusted verifier dependencies. Submissions are supplied offline at runtime.
FROM agent-runtime-toolkits/tb21-log-verifier:1 AS base

FROM base AS merger
RUN python -m pip install --no-cache-dir --only-binary=:all: pandas==2.3.3 pyarrow==22.0.0

FROM base AS sampler
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends r-base-core \
    && rm -rf /var/lib/apt/lists/*
RUN python -m pip install --no-cache-dir --only-binary=:all: numpy==2.3.3 scipy==1.16.2

FROM alexgshaw/circuit-fibsqrt@sha256:29783439f529eaed2145592f15af7a2281161528860392a382c825489030ae3a AS gcc
COPY --from=base /usr/local/ /usr/local/
RUN gcc --version

FROM alexgshaw/winning-avg-corewars@sha256:ad7a6b1c53aed59e10916c692aa7e2ae00042a4283187430aee1e3e79f72d5c6 AS corewars
COPY --from=base /usr/local/ /usr/local/
RUN ldconfig && python -m pytest --version && command -v pmars

FROM alexgshaw/large-scale-text-editing@sha256:719adca3f1388220546ce6a155eee56eff3c4fe318183100320606a210f6b59c AS vim
COPY --from=base /usr/local/ /usr/local/

FROM alexgshaw/headless-terminal@sha256:eb7e209672bf6cef2785fafd9e13509b10626c327bcc2b37f5bf40ca83eaf3aa AS terminal
COPY --from=base /usr/local/ /usr/local/
RUN apt-get update && apt-get install -y vim && rm -rf /var/lib/apt/lists/*
RUN python -m pip install --no-cache-dir --only-binary=:all: requests==2.32.5
# Keep pytest and requests separate from the global packages restored at runtime.
RUN python -m venv --without-pip --system-site-packages /opt/verifier \
    && cp -a /usr/local/lib/python3.13/site-packages/. /opt/verifier/lib/python3.13/site-packages/
ENV PATH="/opt/verifier/bin:${PATH}"

FROM alexgshaw/build-cython-ext@sha256:3612a38fadb89a96f74a1a951fb0b0af734198fd160571eeaba6401593234594 AS cython
COPY --from=base /usr/local/ /usr/local/
RUN git clone --bare --depth 1 --branch 0.5.3 https://github.com/SPOCKnots/pyknotid.git /opt/pyknotid.git \
    && git config --system url.file:///opt/pyknotid.git.insteadOf https://github.com/SPOCKnots/pyknotid.git
RUN python -m venv --without-pip --system-site-packages /opt/verifier
COPY --from=base /usr/local/lib/python3.13/site-packages/ /opt/verifier/lib/python3.13/site-packages/
ENV PATH="/opt/verifier/bin:${PATH}"
