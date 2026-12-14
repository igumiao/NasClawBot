# Stage 1: Build frontend static assets
FROM node:22-alpine AS frontend-builder
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# Stage 2: Node.js runtime for the MCP filesystem server
# MCP filesystem server 2.x declares engines.node >= 24, so the distro package
# (Debian trixie ships Node 20) is not usable. Copy Node 24 from the official image.
FROM node:24-bookworm-slim AS nodejs

# Stage 3: Python runtime
FROM python:3.12-slim
WORKDIR /app

# Use Tsinghua mirror for faster downloads (国内构建加速)
# 海外部署可删除这一段，直接用默认源
RUN sed -i 's|http://deb.debian.org/debian|https://mirrors.tuna.tsinghua.edu.cn/debian|g' /etc/apt/sources.list.d/debian.sources \
    && sed -i 's|http://security.debian.org/debian-security|https://mirrors.tuna.tsinghua.edu.cn/debian-security|g' /etc/apt/sources.list.d/debian.sources

# System deps: ca-certificates + C/C++ runtime libs required by the Node.js binary
# (Node.js comes from the nodejs stage, not from the distro package)
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    libstdc++6 \
    libatomic1 \
    && rm -rf /var/lib/apt/lists/*

# Node.js 24 (MCP filesystem server 2.x requires Node >= 24).
# The Node major tracks the server's engines requirement: bump both together
# when mcp-server-version.txt moves to a server line that needs a newer Node.
COPY --from=nodejs /usr/local/bin/node /usr/local/bin/node
COPY --from=nodejs /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -sf /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -sf /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && node --version && npm --version

# Preinstall the pinned MCP filesystem server so startup needs no npm registry access.
# The version lives in mcp-server-version.txt — the single source of truth also read
# by app/mcp_pool.py. --engine-strict fails the build when the server's engines.node
# does not match the Node.js installed above, instead of failing at container start.
COPY mcp-server-version.txt ./
RUN MCP_FS_SERVER_VERSION="$(cat mcp-server-version.txt)" \
    && npm install -g --engine-strict \
       "@modelcontextprotocol/server-filesystem@${MCP_FS_SERVER_VERSION}"

ENV PYTHONPATH=/app
ENV PIP_INDEX_URL=https://mirrors.tuna.tsinghua.edu.cn/pypi/web/simple/

# Copy Python source and install (pyproject.toml packages.find covers app*;
# hello_agents is kept importable via PYTHONPATH below)
COPY pyproject.toml ./
COPY app/ app/
COPY hello_agents/ hello_agents/
RUN pip install --no-cache-dir .

# Copy built frontend (served by FastAPI at /, /assets, /static)
COPY --from=frontend-builder /app/frontend/dist /app/frontend/dist

# Data directories for persistent volumes
RUN mkdir -p /app/memory/agent-sessions

EXPOSE 18000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "18000"]
