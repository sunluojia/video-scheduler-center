// 把中枢的 OpenAPI 文档写到标准输出，`pnpm api` 接着交给 openapi-typescript 生成 src/api/schema.d.ts。
// 设了 OPENAPI_URL（例如 http://127.0.0.1:8000/openapi.json）就从运行中的中枢读取，本机不用装 Python；
// 没设就用本仓库的 Python 环境直接导出，不启动中枢、不连数据库。
import { execFileSync } from "node:child_process";

const url = process.env.OPENAPI_URL;
if (url) {
  const response = await fetch(url);
  if (!response.ok) throw new Error(`读取 ${url} 失败：${response.status} ${response.statusText}`);
  process.stdout.write(await response.text());
} else {
  execFileSync("uv", ["run", "--package", "vp-center", "python", "-m", "vp_center.app.openapi"], {
    stdio: ["ignore", "inherit", "inherit"],
  });
}
