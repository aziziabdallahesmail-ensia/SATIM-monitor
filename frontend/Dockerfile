# Stage 1: build the static React app.
FROM node:22.20.0-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN --mount=type=cache,id=technocraft-npm,target=/root/.npm npm ci --no-audit --no-fund
COPY . .
RUN npm run build

# Stage 2: serve it with nginx, which also proxies /api/* to the backend service.
FROM nginx:1.27.5-alpine
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 80
HEALTHCHECK --interval=10s --timeout=3s --retries=5 CMD wget -qO- http://127.0.0.1/nginx-health >/dev/null || exit 1
