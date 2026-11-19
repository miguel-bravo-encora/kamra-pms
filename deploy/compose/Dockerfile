ARG FRAPPE_VERSION=version-16
FROM frappe/build:${FRAPPE_VERSION} AS builder

ARG FRAPPE_BRANCH=v16.25.0
USER frappe
COPY --chown=frappe:frappe deploy/compose/apps.json /tmp/apps.json
RUN bench init --apps_path=/tmp/apps.json \
    --frappe-branch="${FRAPPE_BRANCH}" \
    --no-procfile --no-backups --skip-redis-config-generation \
    /home/frappe/frappe-bench

COPY --chown=frappe:frappe . /tmp/kamra
WORKDIR /tmp/kamra
RUN git init -q && git add . && \
    git -c user.name=Kamra -c user.email=kamra@localhost commit -qm "Local build"
WORKDIR /home/frappe/frappe-bench
RUN bench get-app /tmp/kamra && \
    echo '{}' > sites/common_site_config.json && \
    find apps -mindepth 2 -maxdepth 2 -name .git -type d -exec rm -rf {} +

FROM frappe/base:${FRAPPE_VERSION}
USER frappe
COPY --from=builder --chown=frappe:frappe /home/frappe/frappe-bench /home/frappe/frappe-bench
WORKDIR /home/frappe/frappe-bench
RUN mv sites/assets assets
VOLUME ["/home/frappe/frappe-bench/sites", "/home/frappe/frappe-bench/logs"]
USER root
COPY --chmod=755 deploy/compose/entrypoint.sh /usr/local/bin/kamra-entrypoint
COPY --chmod=755 deploy/compose/start.sh /usr/local/bin/kamra-start
USER frappe
ENTRYPOINT ["/usr/local/bin/kamra-entrypoint"]
CMD ["kamra-start"]
