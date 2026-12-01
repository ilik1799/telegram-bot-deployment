FROM postgres:17-bookworm@sha256:1eff563f6c868b9b433566e9f3cf6e5c79fbd3b95bf70ec7277d376cdbfc50d7
COPY --chmod=0755 start-replica.sh /usr/local/bin/
ENTRYPOINT ["start-replica.sh"]
