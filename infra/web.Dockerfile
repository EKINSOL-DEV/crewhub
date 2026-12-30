# Static frontend served by unprivileged nginx with a same-origin /api proxy to the api service.
FROM node:22-alpine@sha256:0a7108bf6c7bf5de370ffb1a3ed6be93d405b43ff159f681a8d18c0e2bc2e402 AS build
WORKDIR /repo/apps/web
COPY apps/web/package*.json ./
# CL-597: no package's install script runs (scripts/npm-install-scripts.txt names the packages that have one, with the reason the build works without it)
RUN npm ci --ignore-scripts
COPY apps/web .
# CL-259: the plugins' screens (plugins/<id>/web, their i18n) are built into the app: the vite alias reaches ../../plugins
COPY plugins /repo/plugins
# CL-423: the Help section on crewhub mcp is rendered from docs/mcp.md (one source, imported with ?raw)
COPY docs/mcp.md /repo/docs/mcp.md
# CL-968: a test of the pages reads the list of models, and the build checks the types of the tests too
COPY config/models.json /repo/config/models.json
# CL-491 A2: the Help's explainer link, set at build time (an https address, or an in-app /t/<KEY> road). NO default and NO ENV line:
# without a value the argument stays UNSET in the build, and the bundle links the public English video (CL-705, HelpDialog's
# EXPLAINER_VIDEO_URL); an EMPTY value builds a bundle with no link.
# A build argument stands in the image and in its build history: NEVER put a secret here (a link only).
ARG VITE_EXPLAINER_URL
RUN npm run build

FROM nginxinc/nginx-unprivileged:1.27-alpine@sha256:65e3e85dbaed8ba248841d9d58a899b6197106c23cb0ff1a132b7bfe0547e4c0
COPY --from=build /repo/apps/web/dist /usr/share/nginx/html
COPY infra/nginx.conf /etc/nginx/conf.d/default.conf
# The rootfs is read-only, so the ipv6 entrypoint script cannot edit default.conf and logs a harmless
# error on every start. Our nginx.conf listens on 8080 only; silence the entrypoint noise.
ENV NGINX_ENTRYPOINT_QUIET_LOGS=1
EXPOSE 8080
