ARG CADDY
FROM caddy:${CADDY}-builder-alpine AS builder
ARG CADDY
ARG SECURITY
ARG CLOUDFLARE
ARG RATELIMIT
RUN xcaddy build v${CADDY} \
    --with github.com/greenpau/caddy-security@${SECURITY} \
    --with github.com/caddy-dns/cloudflare@${CLOUDFLARE} \
    --with github.com/mholt/caddy-ratelimit@${RATELIMIT}

FROM caddy:${CADDY}-alpine
COPY --from=builder /usr/bin/caddy /usr/bin/caddy
