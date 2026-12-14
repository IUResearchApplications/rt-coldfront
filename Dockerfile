FROM ubuntu:24.04 AS base

FROM base AS cfimage

ARG TARGETARCH
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        tzdata \
        libldap2 \
        libsasl2-2 \
        libmariadb3 \
        libkrb5-3 \
        libk5crypto3 \
        libgssapi-krb5-2 \
        libaio1t64 && \
    case "$TARGETARCH" in \
        arm64) ln -s /usr/lib/aarch64-linux-gnu/libaio.so.1t64 /usr/lib/aarch64-linux-gnu/libaio.so.1 ;; \
        *) ln -s /usr/lib/x86_64-linux-gnu/libaio.so.1t64 /usr/lib/x86_64-linux-gnu/libaio.so.1 ;; \
    esac && \
    rm -rf /var/lib/apt/lists/*

FROM cfimage AS builder

RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        tzdata \
        gcc \
        cmake \
        pkg-config \
        build-essential \
        libmariadb-dev \
        libssl-dev \
        libldap2-dev \
        libkrb5-dev \
        libsasl2-dev

COPY --from=ghcr.io/astral-sh/uv:0.13.15 /uv /bin/uv
# Bytecode costs ~38MB of image size but saves ~0.7s on first start of a fresh container; unset to trade it away
ENV UV_COMPILE_BYTECODE=0
ENV UV_LINK_MODE=copy
ENV UV_PYTHON_INSTALL_DIR=/python
ENV UV_PYTHON_PREFERENCE=only-managed

WORKDIR /app

# Install Python before the project for caching
RUN --mount=type=bind,source=.python-version,target=.python-version \
  uv python install

# Prune parts of the managed Python that are not needed at runtime:
# pip/ensurepip, Tcl/Tk + idle, lib2to3, pydoc, man pages, dev headers/configs
RUN rm -rf /python/cpython-3.12*/share/man \
           /python/cpython-3.12*/lib/python3.12/site-packages/pip* \
           /python/cpython-3.12*/lib/python3.12/ensurepip \
           /python/cpython-3.12*/lib/python3.12/idlelib \
           /python/cpython-3.12*/lib/python3.12/tkinter \
           /python/cpython-3.12*/lib/python3.12/lib2to3 \
           /python/cpython-3.12*/lib/python3.12/pydoc_data \
           /python/cpython-3.12*/lib/tcl* \
           /python/cpython-3.12*/lib/tk* \
           /python/cpython-3.12*/lib/itcl* \
           /python/cpython-3.12*/lib/libtcl* \
           /python/cpython-3.12*/bin/2to3* \
           /python/cpython-3.12*/bin/idle* \
           /python/cpython-3.12*/bin/pydoc* \
           /python/cpython-3.12*/bin/pip* \
           /python/cpython-3.12*/bin/python3-config \
           /python/cpython-3.12*/bin/python3.12-config \
           /python/cpython-3.12*/include

RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=.python-version,target=.python-version \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    --mount=type=bind,source=coldfront-custom-resources,target=coldfront-custom-resources \
  uv sync \
        --locked \
        --no-install-project \
        --no-dev \
        --extra ldap \
        --extra oidc \
        --extra mysql \
        --extra aa \
        --extra ccr \
        --extra otel
COPY . /app
RUN --mount=type=cache,target=/root/.cache/uv \
  uv sync \
        --locked \
        --no-dev \
        --extra ldap \
        --extra oidc \
        --extra mysql \
        --extra aa \
        --extra ccr \
        --extra otel && \
    rm -rf /app/coldfront-custom-resources


FROM base AS oracle-client

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates \
        unzip \
        wget && \
    wget -q https://download.oracle.com/otn_software/linux/instantclient/2326400/instantclient-basiclite-linux.x64-23.26.4.0.0.zip -O /tmp/oracle.zip && \
    unzip /tmp/oracle.zip -d /opt/oracle && \
    rm /tmp/oracle.zip && \
    rm -f /opt/oracle/instantclient_23_26/*.jar \
          /opt/oracle/instantclient_23_26/libocci.so* \
          /opt/oracle/instantclient_23_26/libocijdbc* \
          /opt/oracle/instantclient_23_26/libtfojdbc* \
          /opt/oracle/instantclient_23_26/liboramysql* \
          /opt/oracle/instantclient_23_26/fips.so \
          /opt/oracle/instantclient_23_26/fips1403.so \
          /opt/oracle/instantclient_23_26/uidrvci \
          /opt/oracle/instantclient_23_26/genezi \
          /opt/oracle/instantclient_23_26/adrci && \
    apt-get clean && rm -rf /var/lib/apt/lists/*


FROM cfimage

COPY --from=oracle-client /opt/oracle/instantclient_23_26 /opt/oracle/instantclient_23_26
RUN sh -c "echo /opt/oracle/instantclient_23_26 > /etc/ld.so.conf.d/oracle-instantclient.conf" && ldconfig && \
    groupadd -g 1001 coldfrontgroup && useradd -u 1001 -g coldfrontgroup -d /app -s /bin/false coldfrontuser && \
    mkdir -p /data/static /data/slurm/slurm_dump && \
    chown -R coldfrontuser:coldfrontgroup /data
COPY --from=builder --chown=1001:1001 /python /python
COPY --from=builder --chown=1001:1001 /app /app
ENV PATH="/app/.venv/bin:$PATH"
ENV HOME=/app
EXPOSE 8000
USER coldfrontuser
CMD ["gunicorn", "--workers", "3", "--bind", ":8000", "--control-socket", "/tmp/gunicorn.ctl", "coldfront.config.wsgi"]
