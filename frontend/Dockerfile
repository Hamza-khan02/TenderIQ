# DGMarket AI frontend: React 19 + Vite build, served by nginx (which also proxies /api to the backend)
FROM node:24-alpine AS build
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
RUN npm run build

FROM nginx:1.29-alpine
ENV BACKEND_URL=http://backend:8000 \
    APP_ACCESS_TOKEN=""
COPY nginx.conf.template /etc/nginx/templates/default.conf.template
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 8080
