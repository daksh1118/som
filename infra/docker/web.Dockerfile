# syntax=docker/dockerfile:1.7
# SMART on FHIR web app: static build served by unprivileged nginx with strict security headers.
# Build context: the repository root. The demo (MSW) mode is never built into this image.

FROM node:22.16-alpine AS build
WORKDIR /web
COPY web/package.json web/package-lock.json web/.npmrc ./
RUN npm ci --ignore-scripts
COPY web/ ./
ARG VITE_SMART_CLIENT_ID=""
ARG VITE_SMART_ISS=""
ENV VITE_SMART_CLIENT_ID=$VITE_SMART_CLIENT_ID VITE_SMART_ISS=$VITE_SMART_ISS
RUN npm run build && ! grep -rl "mockServiceWorker\|msw" dist/assets

FROM nginxinc/nginx-unprivileged:1.27-alpine AS runtime
# Template is rendered by the image's envsubst entrypoint at start-up (CSP origins per deployment).
COPY infra/docker/nginx/default.conf.template /etc/nginx/templates/default.conf.template
COPY --from=build /web/dist /usr/share/nginx/html
ENV SOM_CSP_CONNECT_SRC="" SOM_CSP_FRAME_ANCESTORS="'none'" NGINX_ENVSUBST_FILTER="^SOM_"
USER 101
EXPOSE 8080
