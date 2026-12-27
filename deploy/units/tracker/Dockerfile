# Vikunja, built from its own unmodified source for one reason: its web pages
# are compiled for the root of a web address, and this house serves them under
# the portal at /tracker/ -- same sign-in, same certificate, and reachable from
# the phone app away from home. The published image cannot be told that.
#
# The source is pinned by commit (v2.9.1). To move it: change VIKUNJA_COMMIT and
# VIKUNJA_VERSION together, build, and open /tracker/ before deploying.
ARG VIKUNJA_COMMIT=69a5f97cf68a876a313444642949f3c3f8d12138
ARG VIKUNJA_VERSION=v2.9.1

# Fetched by commit, so git itself checks that the source is the one named above.
FROM alpine:3.22 AS source
ARG VIKUNJA_COMMIT
RUN apk add --no-cache git && git init -q /src && cd /src \
 && git fetch -q --depth 1 https://github.com/go-vikunja/vikunja.git ${VIKUNJA_COMMIT} \
 && git checkout -q FETCH_HEAD && rm -rf .git

FROM node:26.15.0-alpine AS web
ARG VIKUNJA_VERSION
WORKDIR /build
ENV PUPPETEER_SKIP_DOWNLOAD=true CYPRESS_INSTALL_BINARY=0
COPY --from=source /src/frontend ./
RUN npm install -g corepack && corepack enable && pnpm install --frozen-lockfile
ENV VIKUNJA_FRONTEND_BASE=/tracker/
RUN echo "{\"VERSION\": \"${VIKUNJA_VERSION}\"}" > src/version.json && pnpm run build

FROM golang:1.27-alpine AS api
ARG VIKUNJA_VERSION
RUN apk add --no-cache gcc musl-dev
WORKDIR /src
COPY --from=source /src ./
COPY --from=web /build/dist ./frontend/dist
# SQLite is C, so this is a cgo build linked statically: the image below is empty.
RUN CGO_ENABLED=1 go build -trimpath -tags "netgo osusergo sqlite_omit_load_extension" \
    -ldflags "-s -w -X code.vikunja.io/api/pkg/version.Version=${VIKUNJA_VERSION} -linkmode external -extldflags '-static'" \
    -o /vikunja . && mkdir -p /empty/tmp && chmod 1777 /empty/tmp

FROM scratch
LABEL org.opencontainers.image.source=https://code.vikunja.io/vikunja
LABEL org.opencontainers.image.licenses=AGPL-3.0-or-later
WORKDIR /app/vikunja
COPY --from=api /empty/tmp /tmp
COPY --from=api /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/
COPY --from=api /vikunja vikunja
USER 1000
ENV VIKUNJA_SERVICE_ROOTPATH=/app/vikunja/ VIKUNJA_DATABASE_PATH=/db/vikunja.db
EXPOSE 3456
ENTRYPOINT ["/app/vikunja/vikunja"]
