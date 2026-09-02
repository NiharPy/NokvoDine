# The console, the marketplace, and the token pages.

FROM node:22-slim AS deps
WORKDIR /app
COPY frontend/package.json frontend/package-lock.json* ./
RUN npm ci

FROM node:22-slim AS build
WORKDIR /app
COPY --from=deps /app/node_modules ./node_modules
COPY frontend/ ./
# ⚠️ `NEXT_PUBLIC_*` IS BAKED AT BUILD TIME, NOT READ AT RUNTIME. Next inlines
# it into the client bundle, so changing the API URL or the image host means
# rebuilding this image — setting it in compose alone silently does nothing.
ARG NEXT_PUBLIC_API_URL
ARG NEXT_PUBLIC_IMAGE_HOST
ENV NEXT_PUBLIC_API_URL=$NEXT_PUBLIC_API_URL \
    NEXT_PUBLIC_IMAGE_HOST=$NEXT_PUBLIC_IMAGE_HOST
RUN npm run build

FROM node:22-slim AS runtime
ENV NODE_ENV=production
RUN useradd --create-home --uid 10001 nokvo
WORKDIR /app

# `output: "standalone"` ships only the traced dependencies — a few hundred MB
# smaller than copying node_modules, and a smaller surface with it.
COPY --from=build --chown=nokvo:nokvo /app/.next/standalone ./
COPY --from=build --chown=nokvo:nokvo /app/.next/static ./.next/static
COPY --from=build --chown=nokvo:nokvo /app/public ./public

USER nokvo
EXPOSE 3000
CMD ["node", "server.js"]
