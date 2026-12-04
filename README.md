# TikTok 达人采集与视频下载调度平台

把 TikTok 达人名单提交为批次，平台自动读取主页和近期作品，下载视频并保存原始文件。支持纯 API 接入，也可通过控制台管理批次、查看数据统计、监控集群和配置代理。

## 架构

| 组件 | 职责 |
| --- | --- |
| 中枢 | 提供 REST API 和实时事件，维护批次、任务租约、节点心跳及代理线路状态。PostgreSQL 保存业务记录，S3 兼容存储保存原始视频。 |
| 采集节点 | 读取达人主页和作品列表，按批次规则锁定作品，准备媒体票据。票据失效时负责重新取链。 |
| 下载节点 | 使用媒体票据下载视频、计算 SHA-256，并上传到对象存储。图文作品在批次中标记为跳过。 |
| Web 控制台 | 通过 Nginx 提供静态页面，将 `/api` 请求转发到中枢。 |

## Docker Compose 部署

在仓库根目录执行以下命令。包含采集角色的镜像需要 x86-64 主机。

```sh
cp deploy/.env.center.example deploy/.env
```

在 `deploy/.env` 中填写随机生成的 `VP_CENTER_TOKEN` 和对象存储密钥 `VP_CENTER_S3_SECRET_KEY`，并设置 `POSTGRES_PASSWORD`。通过 Webhook 接收通知时，同时设置 `VP_CENTER_WEBHOOK_SECRET`。

```sh
# 单机纯 API，启动中枢、数据库、对象存储和采集与下载节点
docker compose --env-file deploy/.env -f deploy/compose.yaml --profile all up -d --build

# 需要控制台时，在同一套服务上增加 web
docker compose --env-file deploy/.env -f deploy/compose.yaml --profile all --profile web up -d --build
```

中枢默认在 `http://localhost:8000` 提供服务，接口文档位于 `/docs`。开启 Web 后，在 `http://localhost:8080` 打开控制台并填入 `VP_CENTER_TOKEN`。

### 多机部署

| Profile | 服务组合 |
| --- | --- |
| `all` | 中枢、PostgreSQL、RustFS、采集与下载节点 |
| `hub` | 中枢、PostgreSQL、RustFS、下载节点 |
| `center` | 中枢、PostgreSQL、RustFS |
| `web` | Nginx 控制台，可与中枢同机或单独部署 |
| `worker-edge` | 采集和下载节点 |
| `worker-crawl` | 仅采集节点 |
| `worker-download` | 仅下载节点 |

中枢机器选择 `all`、`hub`、`center` 中的一种。独立 Web 机器用 `WEB_API_UPSTREAM` 指向中枢，例如 `http://192.168.1.10:8000`。

独立节点机器将 `deploy/.env.worker.example` 复制为 `deploy/.env`，设置 `VP_CENTER_URL`、与中枢相同的 `VP_TOKEN` 及唯一的 `VP_NODE_ID`。在中枢的 `VP_CENTER_S3_ENDPOINTS` 增加节点可访问的存储地址，再用节点的 `VP_S3_ENDPOINT` 选择该地址对应的名称。例如中枢为 `lan` 配置 `http://192.168.1.10:9000`，节点填 `VP_S3_ENDPOINT=lan`。用对应节点 Profile 运行同一条 Compose 启动命令即可。

## 纯 API 快速上手

### 提交名单

```sh
API_URL=http://localhost:8000
VP_CENTER_TOKEN='<部署时设置的令牌>'

curl --fail-with-body -sS "$API_URL/api/batches/json" \
  -H "Authorization: Bearer $VP_CENTER_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{
    "name": "达人采集示例",
    "creators": ["@alice", {"name": "Bob", "handle": "https://www.tiktok.com/@bob"}],
    "start": true
  }'
```

`creators` 按名单排列，可混用账号字符串和对象。对象还支持 `oecuid` 和 Base64 编码的二维码 `qr`。接口返回 HTTP 201 和批次 `id`。`start` 默认值为 `false`，草稿可用 `POST /api/batches/{id}/start` 启动。

### 查看进度并获取文件

以下请求均携带同一个 Bearer 令牌。用创建接口返回的批次 ID 填写 BATCH_ID，再从达人列表中取得作品 ID，填写 WORK_ID。

| GET 路径 | 返回内容 |
| --- | --- |
| `/api/batches/{id}` | 批次状态及达人、作品计数 |
| `/api/batches/{id}/creators` | 分页的达人及作品列表 |
| `/api/batches/{id}/export.xlsx` | Excel 交付表，包含成功、失败和待重跑达人 |
| `/api/batches/{id}/diagnostics.csv` | 每次采集、取链、下载尝试的排障记录 |
| `/api/works/{id}` | 作品详情及文件大小、SHA-256、保留时间等信息 |
| `/api/works/{id}/raw` | 原始视频，支持 HTTP Range。尚无文件返回 `404`，过期返回 `410`。 |

```sh
curl --fail-with-body -sS -H "Authorization: Bearer $VP_CENTER_TOKEN" \
  "$API_URL/api/batches/$BATCH_ID/export.xlsx" -o results.xlsx

curl --fail-with-body -sS -H "Authorization: Bearer $VP_CENTER_TOKEN" \
  "$API_URL/api/works/$WORK_ID/raw" -o video.mp4
```

原始视频默认保留 30 天，由 `VP_CENTER_RAW_RETENTION_HOURS` 控制。通过 `POST /api/works/{id}/retry` 可重新下载单条视频，通过 `POST /api/batches/{id}/retry-downloads` 可重试批次中的下载失败项。

### 接收 Webhook

创建批次时传入可选的 `callback_url`。批次完成或取消后，中枢会向该地址发送 HTTP POST，事件分别为 `batch.completed` 和 `batch.cancelled`。消息包含批次信息、状态计数和导出路径。

- `X-VP-Event` 是事件名，`X-VP-Delivery` 是投递 ID。接收方可按投递 ID 去重。
- 配置 `VP_CENTER_WEBHOOK_SECRET` 后，`X-VP-Signature` 为 `sha256=<十六进制摘要>`。接收方用同一密钥对 HTTP 请求体原始字节计算 HMAC-SHA256，再以恒定时间比较签名。
- 返回 `2xx` 即确认送达。网络错误或其他响应状态会退避重试，总计最多 5 次。回调默认仅允许公网地址。

## 自适应调度

- **代理线路**按采集和下载分别设置路由与并发，结合成功率、延迟或下载速度分配任务。线路变慢或被限流时降低频率，冷却后试探恢复。
- **采集身份池**预热并复用浏览器访客会话，优先使用与出口匹配的健康身份。HTTP 读取按配置共享健康身份，浏览器会话独占。
- **下载队列**优先处理即将过期的票据，需要时自动重新取链。中枢根据待下载量和近期下载吞吐调整采集派发速度，并在节点租约过期后重新安排任务。

## video-probe 命令行

使用 Python 3.14 和 uv 在仓库根目录执行。离线核对无需浏览器。在线探测安装 `crawl` 可选依赖，`--listing api` 模式还需要 Chrome。

```sh
uv run --package vp-worker video-probe --signature-check
uv run --package vp-worker --extra crawl video-probe --handle tiktok --json
uv run --package vp-worker --extra crawl video-probe --handle tiktok --listing api --rounds 3 --json
```

可用 `--proxy` 指定探测线路。用 `--help` 查看所有参数。
