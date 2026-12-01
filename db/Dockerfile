FROM postgres:17-bookworm@sha256:1eff563f6c868b9b433566e9f3cf6e5c79fbd3b95bf70ec7277d376cdbfc50d7
RUN install -d -o postgres -g postgres -m 0755 /var/log/pr7-postgres
COPY init.sql /docker-entrypoint-initdb.d/10-init.sql
COPY --chmod=0755 20-roles.sh /docker-entrypoint-initdb.d/
