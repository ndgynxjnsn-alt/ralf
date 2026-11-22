ARG UBUNTU_VERSION=24.04
FROM ubuntu:${UBUNTU_VERSION}

ARG OPENCODE_VERSION=1.19.6
ARG RALF_UID=1000
ARG RALF_GID=1000

RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      ca-certificates curl unzip git jq sudo procps less nano ripgrep \
      python3 python3-venv build-essential \
 && rm -rf /var/lib/apt/lists/*

# OpenCode is downloaded at build time; the running container has no internet.
RUN curl -fsSL https://opencode.ai/install -o /tmp/install-opencode \
 && HOME=/tmp/oc bash /tmp/install-opencode --version "${OPENCODE_VERSION}" --no-modify-path \
 && install -m 0755 /tmp/oc/.opencode/bin/opencode /usr/local/bin/opencode \
 && rm -rf /tmp/oc /tmp/install-opencode \
 && opencode --version

# Unprivileged user matching the host owner of the project folder, with sudo (for apt).
RUN (userdel -r "$(getent passwd ${RALF_UID} | cut -d: -f1)" 2>/dev/null || true) \
 && (getent group ${RALF_GID} >/dev/null || groupadd -g ${RALF_GID} ralf) \
 && useradd -m -s /bin/bash -u ${RALF_UID} -g ${RALF_GID} ralf \
 && echo 'ralf ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/ralf \
 && mkdir -p /workspace /home/ralf/.local/share/opencode /home/ralf/.config/opencode \
 && chown -R ${RALF_UID}:${RALF_GID} /workspace /home/ralf

COPY prompt.md /opt/ralf/prompt.md
COPY entrypoint.sh /opt/ralf/entrypoint.sh
RUN chmod +x /opt/ralf/entrypoint.sh

ENV OPENCODE_DISABLE_AUTOUPDATE=1 \
    OPENCODE_DISABLE_MODELS_FETCH=1 \
    OPENCODE_DISABLE_LSP_DOWNLOAD=1 \
    OPENCODE_DISABLE_SHARE=1

USER ralf
WORKDIR /workspace
ENTRYPOINT ["/opt/ralf/entrypoint.sh"]
