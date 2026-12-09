FROM fedora:45

ARG cacert_url=undefined
ARG short_commit=unknown

LABEL \
    description="Compose Tracking Service" \
    distribution-scope="public" \
    io.k8s.description="Compose Tracking Service" \
    license="MIT" \
    maintainer="CTS developers" \
    name="CTS" \
    url="https://github.com/release-engineering/cts"

WORKDIR /src

RUN dnf -y --setopt=install_weak_deps=False update \
    && dnf -v -y --setopt=install_weak_deps=False install \
        httpd \
        mod_auth_gssapi \
        mod_auth_openidc \
        mod_ldap \
        mod_ssl \
        cyrus-sasl-gssapi \
        python3-defusedxml \
        python3-flask \
        python3-flask-login \
        python3-flask-migrate \
        python3-flask-sqlalchemy \
        python3-ldap \
        python3-marshmallow \
        python3-mod_wsgi \
        python3-openidc-client \
        python3-pip \
        python3-productmd \
        python3-prometheus_client \
        python3-psutil \
        python3-psycopg2 \
        python3-pyyaml \
        python3-sqlalchemy \
        python3-opentelemetry-sdk \
        python3-opentelemetry-instrumentation-flask \
        python3-opentelemetry-instrumentation-sqlalchemy \
        python3-opentelemetry-exporter-otlp-proto-http \
        # Debugging packages \
        net-tools \
        iproute \
        iputils \
        traceroute \
    && dnf -y clean all \
    && rm -f /tmp/*

RUN chmod 755 /var/log/httpd

RUN if [ "$cacert_url" != "undefined" ]; then \
        cd /etc/pki/ca-trust/source/anchors \
        && curl -fLO "$cacert_url" \
        && update-ca-trust extract; \
    fi

COPY requirements.txt .

# Install dependencies not available in fedora
# --break-system-packages is required on Fedora 41+ (PEP 668)
RUN pip3 install --trusted-host pypi.org --break-system-packages -r requirements.txt

COPY . .

# Update version with build metadata https://semver.org/#spec-item-10
RUN sed -i -E "s/(version=\")([^\"]+)/\1\2+$(date -u +'%Y%m%dT%H%M%S').git.$short_commit/" setup.py

RUN mkdir -p /usr/share/cts && cp contrib/cts.wsgi /usr/share/cts/

RUN pip3 install --trusted-host pypi.org --break-system-packages --no-deps -e .

RUN mkdir -p cts/static/ && CTS_DEVELOPER_ENV=1 cts-manager openapispec > cts/static/openapispec.json

EXPOSE 5005

CMD ["./start_cts_from_here"]
