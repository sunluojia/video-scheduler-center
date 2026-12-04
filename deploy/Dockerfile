# 一个文件构建全部镜像，在仓库根目录执行：
#   docker build -f deploy/Dockerfile --target center .
#   docker build -f deploy/Dockerfile --target worker --build-arg WITH_CRAWL=true .
#   docker build -f deploy/Dockerfile --target web .
# center：中枢，只提供接口（REST 和实时更新），运行时只用 Python。
# worker：节点，WITH_CRAWL 为采集角色安装 Chrome 和虚拟屏幕。
# web：页面（可选），Nginx 托管构建好的静态文件，并把 /api 转发给 UPSTREAM_API 指向的中枢。

FROM node:24-slim AS frontend-build
RUN npm install --global pnpm@12.4.2
WORKDIR /web
COPY frontend/package.json frontend/pnpm-lock.yaml ./
RUN pnpm install --frozen-lockfile
COPY frontend/ ./
# 页面直接访问的中枢地址（跨域，中枢要设 VP_CENTER_CORS_ORIGINS）；留空就访问页面所在的站点，由 Nginx 转发。
ARG VITE_API_BASE_URL=""
RUN pnpm build


FROM python:3.14-slim AS python-build
COPY --from=ghcr.io/astral-sh/uv:0.12.7 /uv /bin/
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY packages packages


FROM python-build AS center-build
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-editable --package vp-center


FROM python-build AS worker-build
ARG WITH_CRAWL=false
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-editable --package vp-worker $([ "$WITH_CRAWL" = true ] && echo --extra crawl)


FROM python:3.14-slim AS runtime
RUN useradd --uid 10001 --create-home vp
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
WORKDIR /app


FROM runtime AS center
COPY --from=center-build /app/.venv .venv
USER vp
EXPOSE 8000
CMD ["vp-center", "serve"]


FROM runtime AS worker
ARG WITH_CRAWL=false
COPY --from=worker-build /app/.venv .venv
# 读作品列表的浏览器要有界面，容器里由 Xvfb 提供一块虚拟屏幕；Chrome 只有 x86_64 版本。
RUN if [ "$WITH_CRAWL" = true ]; then \
        apt-get update && apt-get install -y --no-install-recommends xvfb \
        && patchright install --with-deps chrome \
        && install -d -m 1777 /tmp/.X11-unix \
        && rm -rf /var/lib/apt/lists/*; \
    fi
COPY --chmod=755 deploy/worker-entrypoint.sh /usr/local/bin/worker-entrypoint
RUN install -d -o vp -g vp /app/data
USER vp
ENTRYPOINT ["worker-entrypoint"]
CMD ["vp-worker"]


FROM nginx:1.30-alpine AS web
# 启动时按模板生成配置：填入中枢地址，以及容器自己的 DNS 服务器（每次请求现查中枢的 IP）。
ENV UPSTREAM_API=http://center:8000 NGINX_ENTRYPOINT_LOCAL_RESOLVERS=1
COPY deploy/nginx.conf.template /etc/nginx/templates/default.conf.template
COPY --from=frontend-build /web/dist /usr/share/nginx/html
