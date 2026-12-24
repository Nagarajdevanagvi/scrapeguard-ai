# ScrapeGuard AI dashboard: static build served by nginx. Build from the repo root:
#   docker build -f frontend/Dockerfile --build-arg VITE_API_BASE_URL=http://localhost:8000 -t scrapeguard-frontend .
FROM node:20-alpine AS build
WORKDIR /app
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
# The API address is baked into the build; it must be reachable from the user's browser.
ARG VITE_API_BASE_URL=http://localhost:8000
ENV VITE_API_BASE_URL=$VITE_API_BASE_URL
RUN npm run build

FROM nginx:1.27-alpine
COPY frontend/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 80
