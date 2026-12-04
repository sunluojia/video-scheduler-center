"""导出中枢的 OpenAPI 文档，前端据此生成接口类型。只建应用不启动，不连数据库：

uv run --package vp-center python -m vp_center.app.openapi > openapi.json
"""

import json
import sys

from pydantic import SecretStr

from vp_center.app.main import create_app
from vp_center.app.settings import CenterSettings


def main() -> None:
    app = create_app(CenterSettings(token=SecretStr("openapi")))
    sys.stdout.buffer.write(json.dumps(app.openapi(), ensure_ascii=False, indent=2).encode())


if __name__ == "__main__":
    main()
