# SynAPS-ProgramPlan for a closed network: Astra Linux SE 1.8, the system Python 3.11 and OpenJDK 17
# from the vendor's frozen 1.8.7 repository, and the product installed from the offline wheelhouse
# against the hashes in requirements-hashed.txt. Nothing is downloaded while the product is installed.
#
#   python scripts/fetch_wheelhouse.py --target linux-cp311
#   docker build --tag synaps-programplan:0.1.0 .
#   docker run --rm --read-only --tmpfs /tmp --network none --cap-drop ALL \
#       --security-opt no-new-privileges synaps-programplan:0.1.0 doctor
#
# Behind a proxy with its own CA (both stay out of the image):
#   docker build --network host --build-arg https_proxy=http://proxy:3128 \
#       --secret id=build_ca,src=ca.pem --tag synaps-programplan:0.1.0 .
#
# A container shares the kernel of its host: the mandatory access control of Astra Linux SE
# applies on the host, not inside the image. See docs/admin-guide.md, section «Контейнер».

# The vendor's universal base image (Astra Linux SE 1.8.7), pinned by digest.
ARG BASE_IMAGE=registry.astralinux.ru/library/astra/ubi18@sha256:786169c9a41bfd3de0f5096f7c9e392abc0514284f780f15f6d2192658fa917a
FROM ${BASE_IMAGE}

ARG VERSION=0.1.0
LABEL org.opencontainers.image.title="SynAPS-ProgramPlan" \
      org.opencontainers.image.description="Consolidated R&D programme plan: import, conflicts, variants, risk, workbench" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.source="https://github.com/KonkovDV/SynAPS-ProgramPlan" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.base.name="registry.astralinux.ru/library/astra/ubi18"

# The only step with network: the system packages from the frozen 1.8.7 repository of the base image
# (in the closed network, from its Astra Linux mirror). An optional build CA is read from a secret,
# readable by the _apt user that downloads; a secret never stays in a layer.
RUN --mount=type=secret,id=build_ca,required=false,mode=0444 \
    set -eu; \
    ca=""; if [ -s /run/secrets/build_ca ]; then ca="-o Acquire::https::CaInfo=/run/secrets/build_ca"; fi; \
    apt-get $ca -o Acquire::Retries=5 update; \
    DEBIAN_FRONTEND=noninteractive apt-get $ca -o Acquire::Retries=5 install -y --no-install-recommends \
        python3 python3-venv openjdk-17-jre-headless; \
    rm -rf /var/lib/apt/lists/*

# The installation of docs/admin-guide.md, section 2: checksums, a venv made by the system Python,
# its pip replaced by the pinned one, every package against its hash, the product wheel, pip check.
# The wheelhouse is bind-mounted, so no copy of it stays in a layer.
RUN --mount=type=bind,source=wheelhouse,target=/wheelhouse \
    --mount=type=bind,source=requirements-pip.txt,target=/tmp/requirements-pip.txt \
    --mount=type=bind,source=requirements-hashed.txt,target=/tmp/requirements-hashed.txt \
    set -eu; \
    cd /wheelhouse && sha256sum --check --quiet SHA256SUMS; \
    python3 -m venv /opt/synaps-programplan; \
    /opt/synaps-programplan/bin/python -m pip install --no-cache-dir --no-index --find-links /wheelhouse \
        --require-hashes -r /tmp/requirements-pip.txt; \
    /opt/synaps-programplan/bin/python -m pip install --no-cache-dir --no-index --find-links /wheelhouse \
        --ignore-requires-python -r /tmp/requirements-hashed.txt; \
    /opt/synaps-programplan/bin/python -m pip install --no-cache-dir --no-index --no-deps \
        /wheelhouse/synaps_programplan-${VERSION}-py3-none-any.whl; \
    /opt/synaps-programplan/bin/python -m pip check

# A numeric user without a shell or a home, so that runAsNonRoot can verify it without /etc/passwd.
RUN groupadd --system --gid 10001 synaps \
    && useradd --system --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent \
       --shell /usr/sbin/nologin synaps \
    && mkdir /work && chown 10001:10001 /work

ENV PATH=/opt/synaps-programplan/bin:${PATH} \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LANG=C.UTF-8

# Programs, plans and the decision journal live in a volume mounted here.
WORKDIR /work
USER 10001:10001

# The workbench serves HTTP on its --port; the image itself is a command line, so there is no
# HEALTHCHECK: a check of the workbench would need one of its tokens.
ENTRYPOINT ["SynAPS-ProgramPlan"]
CMD ["--help"]
