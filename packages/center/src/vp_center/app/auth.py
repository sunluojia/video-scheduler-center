"""令牌：全集群一个令牌（授权码），节点调用 /v1、页面调用 /api 都以 Bearer 方式携带。

以后改成按节点、角色或使用人签发，只需换掉传给 BearerAuth 的校验函数，路由不用动。
"""

import secrets
from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import SecretStr

type Verifier = Callable[[str], bool]

_bearer = HTTPBearer(auto_error=False)


def shared_token(token: SecretStr) -> Verifier:
    """全集群共用一个令牌，按常量时间比较。"""
    expected = token.get_secret_value().encode()
    return lambda supplied: secrets.compare_digest(supplied.encode(), expected)


class BearerAuth:
    """FastAPI 依赖：令牌不对回 401。"""

    def __init__(self, verify: Verifier) -> None:
        self._verify = verify

    async def __call__(
        self, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)]
    ) -> None:
        if credentials is None or not self._verify(credentials.credentials):
            raise HTTPException(401, "令牌无效", headers={"WWW-Authenticate": "Bearer"})
