# syntax=docker/dockerfile:1
#
# Next.js website (customer and employee pages), built in stages, run as a non-root user.
#
#   docker build -t taskforce-frontend frontend
#
# Nothing secret is baked in. Pages are server-rendered on demand and every secret (Auth.js, LiveKit,
# the agent key) is read from the environment at RUN time, so the build needs no environment at all.

ARG NODE_VERSION=22

# ---- deps: the locked dependencies -------------------------------------------------------------------------------
FROM node:${NODE_VERSION}-alpine AS deps
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci

# ---- build: the production build (output: "standalone", see next.config.ts) --------------------------------------
FROM node:${NODE_VERSION}-alpine AS build
WORKDIR /app
ENV NEXT_TELEMETRY_DISABLED=1
COPY --from=deps /app/node_modules ./node_modules
COPY . .
RUN npm run build

# ---- runtime: only what the standalone server needs --------------------------------------------------------------
FROM node:${NODE_VERSION}-alpine AS runner
WORKDIR /app
ENV NODE_ENV=production \
    NEXT_TELEMETRY_DISABLED=1 \
    PORT=3000 \
    HOSTNAME=0.0.0.0

# The official image already has an unprivileged "node" user.
COPY --from=build --chown=node:node /app/.next/standalone ./
COPY --from=build --chown=node:node /app/.next/static ./.next/static
COPY --from=build --chown=node:node /app/public ./public
USER node
EXPOSE 3000

# /login is a public page, so this checks that the server is up and rendering.
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=5 \
  CMD wget -q -O /dev/null http://127.0.0.1:3000/login || exit 1

CMD ["node", "server.js"]
