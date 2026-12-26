# syntax=docker/dockerfile:1.7-labs
# Pixamind image: the indexer (`sync`) and the PostgREST API server (`server`) of
# the Pixa social layer. Built like the Hivemind image it derives from; the unix
# user, paths and database roles keep their hivemind names for compatibility.
# Use scripts/ci/build_ci_base_image.sh to build a new version of the CI base image. It must be properly tagged and pushed to the container registry.

ARG POSTGREST_VERSION=409108966606eba9e8f270c76dfb929cae65dba3

# Mirror of registry.gitlab.syncad.com/hive/common-ci-configuration/postgrest
FROM --platform=$TARGETPLATFORM pixadock/postgrest:${POSTGREST_VERSION} AS pure_postgrest

FROM --platform=$TARGETPLATFORM python:3.14-slim-bookworm as runtime

ARG TARGETPLATFORM
ARG BUILDPLATFORM
ARG COMMON_CI_REF=develop
ARG PIP_INDEX_URL
ARG PIP_TRUSTED_HOST

ENV LANG=en_US.UTF-8
ENV PIP_INDEX_URL=${PIP_INDEX_URL}
ENV PIP_TRUSTED_HOST=${PIP_TRUSTED_HOST}
ENV TARGETPLATFORM=${TARGETPLATFORM}
ENV BUILDPLATFORM=${BUILDPLATFORM}

# Fetch HAF setup script from common-ci-configuration (no submodule needed)
COPY docker/setup_os.sh /root/setup_os.sh

RUN <<EOF
  set -e
  chmod +x /root/setup_os.sh

  # Install auto-apt-proxy for automatic apt caching proxy detection (safe no-op when no proxy available)
  apt update && apt install -y --no-install-recommends auto-apt-proxy && rm -rf /var/lib/apt/lists/*

  apt update && DEBIAN_FRONTEND=noniteractive apt install -y  \
    bash \
    joe \
    sudo \
    git \
    ca-certificates \
    postgresql-client \
    libpq-dev \
    wget \
    procps \
    xz-utils \
    python3-cffi \

  DEBIAN_FRONTEND=noniteractive apt-get clean && rm -rf /var/lib/apt/lists/*

  /root/setup_os.sh --haf-admin-account="haf_admin"
  # This user needs UID of 1000 to be able to save logs to cache when run in CI
  if ! id -u "hivemind" >/dev/null 2>&1; then
    if getent passwd 1000 >/dev/null 2>&1; then
      useradd -ms /bin/bash -c "Hivemind service account" "hivemind" --groups users
    else
      useradd -ms /bin/bash -c "Hivemind service account" -u 1000 "hivemind" --groups users
    fi
  fi
  # Grant hivemind sudo access for CI operations (e.g., relaxing pgdata permissions for caching)
  echo "hivemind ALL=(ALL) NOPASSWD:ALL" >> /etc/sudoers
EOF

COPY --chmod=755 --from=pure_postgrest /bin/postgrest /usr/local/bin

SHELL ["/bin/bash", "-c"] 

FROM runtime AS ci-base-image

ARG PIP_INDEX_URL
ARG PIP_TRUSTED_HOST
ENV PIP_INDEX_URL=${PIP_INDEX_URL}
ENV PIP_TRUSTED_HOST=${PIP_TRUSTED_HOST}
ENV LANG=en_US.UTF-8
SHELL ["/bin/bash", "-c"]

RUN <<EOF
  set -e

  apt update
  DEBIAN_FRONTEND=noniteractive apt install -y gcc g++ libffi-dev

  git config --global --add safe.directory /home/hivemind/app
EOF

USER hivemind

ENV PATH=/home/hivemind/.local/bin:${PATH}

RUN <<EOF
  pip install --no-cache-dir --upgrade pip setuptools
  pip install --no-cache-dir --verbose --user tox==4.23.2
EOF

FROM ci-base-image AS builder

WORKDIR /home/hivemind

SHELL ["/bin/bash", "-c"] 

COPY --chown=hivemind:hivemind . /home/hivemind/app

ARG API_VERSION="0.0.0-dev"
RUN cd /home/hivemind/app \
    && find . -name 'endpoint_schema.sql' -o -name 'hafah_openapi.sql' | while read -r f; do \
         sed -i 's|"version": "[^"]*"|"version": "'"$API_VERSION"'"|' "$f"; \
         sed -i 's|^  version: .*|  version: '"$API_VERSION"'|' "$f"; \
       done

RUN ./app/scripts/ci/build.sh

FROM runtime AS instance

ARG BUILD_TIME
ARG GIT_COMMIT_SHA
ARG GIT_CURRENT_BRANCH
ARG GIT_LAST_LOG_MESSAGE
ARG GIT_LAST_COMMITTER
ARG GIT_LAST_COMMIT_DATE
ARG COMMON_CI_REF=develop
LABEL org.opencontainers.image.created="$BUILD_TIME"
LABEL org.opencontainers.image.url="https://pixa.org/"
LABEL org.opencontainers.image.documentation="https://github.com/pixagram-blockchain/pixamind"
LABEL org.opencontainers.image.source="https://github.com/pixagram-blockchain/pixamind"
#LABEL org.opencontainers.image.version="${VERSION}"
LABEL org.opencontainers.image.revision="$GIT_COMMIT_SHA"
LABEL org.opencontainers.image.licenses="MIT"
LABEL org.opencontainers.image.ref.name="Pixamind"
LABEL org.opencontainers.image.title="Pixamind"
LABEL org.opencontainers.image.description="Social indexer and JSON-RPC API of the Pixa blockchain (Hivemind fork)"
LABEL io.hive.image.branch="$GIT_CURRENT_BRANCH"
LABEL io.hive.image.commit.log_message="$GIT_LAST_LOG_MESSAGE"
LABEL io.hive.image.commit.author="$GIT_LAST_COMMITTER"
LABEL io.hive.image.commit.date="$GIT_LAST_COMMIT_DATE"

ARG HTTP_PORT=8080
ENV HTTP_PORT=${HTTP_PORT}

# Lets use by default host address from default docker bridge network
ARG POSTGRES_URL="postgresql://hivemind@haf-instance:5432/haf_block_log"
ENV POSTGRES_URL=${POSTGRES_URL}

ARG POSTGRES_ADMIN_URL="postgresql://haf_admin@172.17.0.1:5432/haf_block_log"
ENV POSTGRES_ADMIN_URL=${POSTGRES_ADMIN_URL}

ARG USE_POSTGREST=1
ENV USE_POSTGREST=${USE_POSTGREST}

ENV PGRST_DB_SCHEMA="hivemind_endpoints"
ENV PGRST_DB_ANON_ROLE="hivemind"
ENV PGRST_DB_ROOT_SPEC="home"

ENV LANG=en_US.UTF-8

USER hivemind
WORKDIR /home/hivemind

SHELL ["/bin/bash", "-c"] 

COPY --from=builder --chown=hivemind:hivemind  /home/hivemind/app/dist /home/hivemind/dist 
COPY --from=builder --chown=hivemind:hivemind  /home/hivemind/.hivemind-venv /home/hivemind/.hivemind-venv 
COPY --from=builder --chown=hivemind:hivemind  /home/hivemind/app/docker/docker_entrypoint.sh .
COPY --from=builder --chown=hivemind:hivemind  /home/hivemind/app/docker/block-processing-healthcheck.sh .
COPY --from=builder --chown=hivemind:hivemind  /home/hivemind/app/scripts /home/hivemind/app

# Fetch HAF scripts from common-ci-configuration (no submodule needed)
COPY --chown=hivemind:hivemind --chmod=755 docker/haf_scripts/create_haf_app_role.sh /home/hivemind/haf/scripts/create_haf_app_role.sh
COPY --chown=hivemind:hivemind --chmod=755 docker/haf_scripts/common.sh /home/hivemind/haf/scripts/common.sh
ADD --chmod=755 https://raw.githubusercontent.com/openhive-network/common-ci-configuration/${COMMON_CI_REF}/haf-app-tools/scripts/run_with_reconnect.sh /usr/local/bin/run_with_reconnect.sh
COPY --from=builder --chown=hivemind:hivemind  /home/hivemind/app/mock_data/block_data /home/hivemind/app/mock_data/block_data
COPY --from=builder --chown=hivemind:hivemind  /home/hivemind/app/mock_data/vops_data /home/hivemind/app/mock_data/vops_data
# No --exclude needed: reputation_tracker and pafah (PAFAH, Pixagram's HAfAH) have no nested submodules
COPY --from=builder --chown=hivemind:hivemind  /home/hivemind/app/reputation_tracker /home/hivemind/app/reputation_tracker
COPY --from=builder --chown=hivemind:hivemind  /home/hivemind/app/pafah /home/hivemind/app/pafah

# JSON rpc service
EXPOSE ${HTTP_PORT}

STOPSIGNAL SIGINT

ENTRYPOINT [ "/home/hivemind/docker_entrypoint.sh" ]
