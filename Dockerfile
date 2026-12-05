# syntax=docker/dockerfile:1
FROM python:3.12-slim-trixie AS os-base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    HF_HOME=/opt/verifier-models HF_HUB_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1 \
    TOKENIZERS_PARALLELISM=false ANONYMIZED_TELEMETRY=false \
    OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 MKL_NUM_THREADS=2 \
    RERANK_MODEL_NAME=cross-encoder/ms-marco-MiniLM-L6-v2 \
    RERANK_MODEL_REVISION=233902d25c440f23af6f7d6e94d2946bac0bee0a
WORKDIR /app
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 verifier \
    && useradd --uid 10001 --gid 10001 --create-home verifier

# Rebuild Debian's installed OpenSSL binaries with the upstream 3.5 fixes.
# The compiler, source archives and build dependencies stay in the builder.
FROM os-base AS openssl-builder
ADD --checksum=sha256:2e24213ed33ee71044e15a5639c0a97cfbccf72514b26e6f7a707aa69af84bea https://github.com/openssl/openssl/commit/f3acb0a3328046741479482c51cec815839e1b05.diff /patches/CVE-2026-124709.diff
ADD --checksum=sha256:74b089fc3cb3e4bd169e87bc61bbed57a1d2524edcfc5b9fc1c5870b933f60d0 https://github.com/openssl/openssl/commit/734c6cd7444bdbf589bfec917e47598c1b21ddd3.diff /patches/CVE-2026-107494.diff
COPY deploy/build-openssl.sh /usr/local/src/build-openssl.sh
RUN sh /usr/local/src/build-openssl.sh > /tmp/openssl-build.log 2>&1 \
    || { failure=$?; tail -80 /tmp/openssl-build.log; exit "$failure"; }

FROM os-base AS sqlite-builder
COPY deploy/sqlite-backports/ /patches/
COPY deploy/build-sqlite.sh /usr/local/src/build-sqlite.sh
COPY deploy/backport_evidence.py /usr/local/src/backport_evidence.py
RUN sh /usr/local/src/build-sqlite.sh > /tmp/sqlite-build.log 2>&1 \
    || { failure=$?; tail -80 /tmp/sqlite-build.log; exit "$failure"; }
RUN python /usr/local/src/backport_evidence.py sqlite3 /usr/local/src/build-sqlite.sh \
    /patches /out/library.sha256 /out/security-evidence.json

# The release installs the patched package from sqlite-builder. CI separately
# compiles the upstream test harness against that same patched source tree.
FROM sqlite-builder AS sqlite-regression
RUN sh /usr/local/src/build-sqlite.sh test

FROM os-base AS util-linux-builder
COPY deploy/util-linux-backports/ /patches/
COPY deploy/build-util-linux.sh /usr/local/src/build-util-linux.sh
COPY deploy/backport_evidence.py /usr/local/src/backport_evidence.py
RUN sh /usr/local/src/build-util-linux.sh > /tmp/util-linux-build.log 2>&1 \
    && { grep -Ei ' tests? passed|unsupported in docker environment' /tmp/util-linux-build.log | tail -20; } \
    || { failure=$?; grep -Ein 'error:|fatal:|undefined reference|permission denied|not found|FAILED|\*\*\* \[' /tmp/util-linux-build.log | head -60; \
         tail -25 /tmp/util-linux-build.log; exit "$failure"; }
RUN python /usr/local/src/backport_evidence.py util-linux /usr/local/src/build-util-linux.sh \
    /patches /out/libmount.sha256 /out/security-evidence.json

FROM os-base AS runtime
COPY --from=util-linux-builder /out/security-evidence.json /usr/share/verifier/backports/util-linux.json
COPY --from=sqlite-builder /out/security-evidence.json /usr/share/verifier/backports/sqlite3.json
RUN --network=none --mount=type=bind,from=util-linux-builder,source=/out,target=/run/util-linux-packages \
    set -eu; \
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends --no-remove /run/util-linux-packages/*.deb; \
    while read -r package version; do \
        test "$(dpkg-query -W -f='${Version}' "$package")" = "$version"; \
        test "$(dpkg-query -W -f='${source:Version}' "$package")" = '2.41.5-0+deb13u1+verifier1'; \
    done < /run/util-linux-packages/versions; \
    cd /; sha256sum -c /run/util-linux-packages/libmount.sha256; \
    apt-get check
# CVE-2025-69720 affects the infocmp utility. Keep the terminfo database and libraries.
RUN printf '%s\n' 'path-exclude=/usr/bin/infocmp' > /etc/dpkg/dpkg.cfg.d/verifier-ncurses \
    && rm -f /usr/bin/infocmp
RUN --mount=type=bind,from=sqlite-builder,source=/out,target=/run/sqlite-build \
    dpkg -i /run/sqlite-build/libsqlite3-0_*.deb \
    && install -D -m 0644 /run/sqlite-build/library.sha256 /usr/share/doc/libsqlite3-0/verifier-library.sha256 \
    && sha256sum -c /usr/share/doc/libsqlite3-0/verifier-library.sha256 \
    && apt-get check
COPY requirements-production.txt /app/requirements-production.txt
RUN python -m pip install --no-cache-dir --upgrade pip==26.3 \
    && python -m pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch==2.14.0 \
    && python -m pip install --no-cache-dir -r requirements-production.txt \
    && python -m pip check
COPY app/pilot/ /app/app/pilot/
COPY app/customer_main.py app/pilot_worker.py app/pilot_task.py app/pilot_admin.py /app/app/
COPY app/extraction/ /app/app/extraction/
COPY app/agents/table.py app/agents/chart.py app/agents/text.py /app/app/agents/
COPY app/pipelines/ /app/app/pipelines/
COPY app/retrieval/ /app/app/retrieval/
COPY app/verification/ /app/app/verification/
COPY app/reasoning/ /app/app/reasoning/
COPY app/services/ /app/app/services/
COPY app/ui/calculation.py /app/app/ui/calculation.py
COPY app/ui/claim_interpretation.py /app/app/ui/claim_interpretation.py
COPY scripts/ /app/scripts/
COPY deploy/*.py /app/deploy/
COPY deploy/vulnerability-assessments.json /app/deploy/vulnerability-assessments.json
RUN python -c "import streamlit, supabase, pymupdf, pdfplumber, torch, httpx, jsonschema; print('Dependency imports OK')" \
    && HF_HUB_OFFLINE=0 python deploy/warm_model.py \
    && python -m pip freeze --all > /app/deploy/installed-requirements.txt \
    && mkdir -p /var/lib/verifier /backups /backup-secrets \
    && chown -R 10001:10001 /var/lib/verifier /backups /backup-secrets \
    && chmod 700 /backups /backup-secrets \
    && chmod -R a+rX /opt/verifier-models
COPY supabase/storage_schema.sql /app/supabase/storage_schema.sql
USER 10001:10001
ENTRYPOINT ["python", "deploy/entrypoint.py"]
CMD ["web"]

# Separate branch: Chroma remains available for local fixtures and migration.
# It is never installed in an ancestor of the customer cloud release.
FROM runtime AS local-release
USER root
COPY requirements-local.txt /app/requirements-local.txt
RUN python -m pip install --no-cache-dir -r requirements-local.txt \
    && python -m pip check \
    && python -m pip freeze --all > /app/deploy/installed-requirements.txt
ENV CUSTOMER_STORAGE=local BETA_PRODUCTION=0 CUSTOMER_MAX_UPLOAD_MB=10
USER 10001:10001

FROM local-release AS local-security-audit
USER root
RUN python -m pip install --no-cache-dir pip-audit==2.9.0 \
    && python scripts/dependency_audit.py

FROM runtime AS cloud-runtime-build
ENV CUSTOMER_STORAGE=supabase BETA_PRODUCTION=1 CUSTOMER_MAX_UPLOAD_MB=4 \
    CUSTOMER_CACHE_ROOT=/tmp/claim-verifier-cache \
    CLAIM_VERIFIER_LOG_DIR=/tmp/claim-verifier-logs PORT=8501
USER root
RUN --mount=type=bind,from=openssl-builder,source=/out,target=/run/openssl-packages \
    set -eu; set -- /run/openssl-packages/*.deb; \
    if [ -f "$1" ]; then dpkg -i "$@"; fi; \
    apt-get purge -y mount; \
    printf '%s\n' 'path-exclude=/usr/bin/nsenter' > /etc/dpkg/dpkg.cfg.d/verifier-runtime; \
    rm -f /usr/bin/nsenter; \
    for tool in mount umount nsenter; do if command -v "$tool"; then exit 1; fi; done; \
    apt-get check; \
    python -c "import ssl; assert ssl.create_default_context().cert_store_stats()['x509_ca'] > 0; print(ssl.OPENSSL_VERSION)"
RUN python -c "from importlib.util import find_spec; from importlib.metadata import packages_distributions; assert find_spec('chromadb') is None; assert 'chromadb' not in packages_distributions(); print('Cloud release contains no Chroma')" \
    && touch /app/deploy/cloud-only \
    && python -m pip uninstall --yes pip \
    && python deploy/runtime_hardening.py snapshot \
    && find /usr -xdev -type f -perm /6000 -exec chmod a-s '{}' + \
    && python deploy/runtime_hardening.py check
RUN python deploy/assemble_cloud_root.py /cloud-root

# Begin with an empty filesystem: no libacl1, and no consumer left behind with
# a missing shared library. Build, local/backup and release have distinct roots.
FROM scratch AS cloud-runtime
COPY --from=cloud-runtime-build /cloud-root/ /
COPY --from=cloud-runtime-build /usr/local/ /usr/local/
COPY --from=cloud-runtime-build /opt/verifier-models/ /opt/verifier-models/
COPY --from=cloud-runtime-build /app/ /app/
ENV PATH=/usr/local/bin:/usr/bin:/bin LANG=C.UTF-8 \
    PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    HF_HOME=/opt/verifier-models HF_HUB_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1 \
    TOKENIZERS_PARALLELISM=false ANONYMIZED_TELEMETRY=false \
    OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 MKL_NUM_THREADS=2 \
    RERANK_MODEL_NAME=cross-encoder/ms-marco-MiniLM-L6-v2 \
    RERANK_MODEL_REVISION=233902d25c440f23af6f7d6e94d2946bac0bee0a \
    CUSTOMER_STORAGE=supabase BETA_PRODUCTION=1 CUSTOMER_MAX_UPLOAD_MB=4 \
    CUSTOMER_CACHE_ROOT=/tmp/claim-verifier-cache \
    CLAIM_VERIFIER_LOG_DIR=/tmp/claim-verifier-logs PORT=8501
WORKDIR /app
RUN ["/usr/sbin/ldconfig", "/usr/local/lib"]
RUN --network=none ["python", "-c", "import ssl, bz2, lzma, sqlite3, ctypes, readline, uuid; assert ssl.create_default_context().cert_store_stats()['x509_ca'] > 0"]
USER 10001:10001
ENTRYPOINT ["python", "deploy/entrypoint.py"]
CMD ["web"]

# readelf stays in the build stage; inspect every ELF, including wheel payloads.
FROM util-linux-builder AS acl-runtime-check
COPY deploy/check_acl_root.py /check_acl_root.py
RUN --network=none --mount=type=bind,from=cloud-runtime,source=/,target=/image \
    python /check_acl_root.py /image > /acl-check.txt && cat /acl-check.txt

FROM cloud-runtime AS security-audit
USER 0:0
COPY --from=sqlite-regression /out/regression-passed /tmp/sqlite-regression-passed
RUN ["python", "-m", "venv", "/opt/verifier-audit"]
RUN ["/opt/verifier-audit/bin/python", "-m", "pip", "install", "--no-cache-dir", "--upgrade", "pip==26.3"]
RUN ["/opt/verifier-audit/bin/python", "-m", "pip", "install", "--no-cache-dir", "pip-audit==2.9.0"]
RUN ["/opt/verifier-audit/bin/python", "scripts/dependency_audit.py"]

FROM cloud-runtime AS release
COPY --from=acl-runtime-check /acl-check.txt /usr/share/verifier/acl-check.txt
EXPOSE 8501
RUN --network=none ["python", "-c", "import sys; sys.path.insert(0, '/app/app'); from pilot.cloud_graph import JobSaver; from pipelines.langgraph_review import build_graph; from retrieval.cloud_vectors import Collection; build_graph(None)"]
