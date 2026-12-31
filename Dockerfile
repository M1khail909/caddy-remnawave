ARG CADDY=2.11.9
FROM caddy:${CADDY}-builder-alpine AS builder
ARG CADDY
ARG SECURITY=v1.8.1
ARG CLOUDFLARE=v0.2.4
ARG RATELIMIT=v0.1.0
RUN xcaddy build v${CADDY} \
    --with github.com/greenpau/caddy-security@${SECURITY} \
    --with github.com/caddy-dns/cloudflare@${CLOUDFLARE} \
    --with github.com/mholt/caddy-ratelimit@${RATELIMIT}

FROM caddy:${CADDY}-alpine
COPY --from=builder /usr/bin/caddy /usr/bin/caddy
