"""从作品列表选出截止时间前最新的几条。

普通作品按发布时间倒序出现，置顶作品只在第一页、按自己的发布时间参与排名；图文和视频一起占位。
读到一条严格早于第 limit 名的普通作品（或读到末页）就能确定前 limit 条，不用再往下翻。
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from vp_worker.crawl.tiktok.pages import (
    DEFAULT_MAX_VIDEO_HEIGHT,
    PROFILE_URL,
    Json,
    media_candidates,
)

CREATOR_BATCH_LIMIT = 15
"""免签名接口一批最多回这么多条，而且不报 hasMore。"""


@dataclass(frozen=True)
class Post:
    """选中的一条作品；视频带着列表里给的播放地址。"""

    id: str
    url: str
    photo: bool
    published_at: datetime
    description: str
    topics: list[str]
    media: list[str]
    duration_seconds: float | None


def _page(page: object) -> tuple[bool, list[object], str]:
    """校验一页作品列表，返回有没有下一页、作品和下一页的游标。"""
    if not isinstance(page, dict) or page.get("statusCode", 0) not in (0, "0"):
        raise ValueError("作品列表返回失败状态或非对象")
    more, items, cursor = page.get("hasMore"), page.get("itemList"), page.get("cursor")
    if not isinstance(more, bool | int) or more not in (0, 1):
        raise ValueError("作品列表缺少有效的 hasMore")
    if items is None and not more:
        items = []
    if not isinstance(items, list):
        raise ValueError("作品列表缺少有效的 itemList")
    if more and cursor in (None, ""):
        raise ValueError("作品列表有下一页，但没有游标")
    return bool(more), items, str(cursor)


def _rank(item: Json) -> tuple[int, int]:
    """按发布时间倒序，同一秒的按 ID 倒序。"""
    return -int(item["createTime"]), -int(item["id"])


def _work(item: object) -> tuple[str, Json]:
    """校验排序和拼作品地址要用的字段，返回作品 ID 和作品。"""
    if not isinstance(item, dict):
        raise ValueError("作品不是对象")
    try:
        _rank(item)
        handle = item["author"]["uniqueId"]
    except (KeyError, TypeError, ValueError, OverflowError) as error:
        raise ValueError(f"作品缺少有效的 id、createTime 或作者：{error!r}") from error
    if not isinstance(handle, str):
        raise ValueError("作品的作者没有 uniqueId")
    return str(item["id"]), item


def _oldest(items: Iterable[Json], oldest: int | None = None) -> int | None:
    """普通作品里最早的发布时间。置顶作品不按时间顺序出现，不算。"""
    times = [int(item["createTime"]) for item in items if not item.get("isPinnedItem")]
    if oldest is not None:
        times.append(oldest)
    return min(times, default=None)


def _top(items: Iterable[Json], cutoff: datetime, limit: int) -> list[Json]:
    """截止时间前（含）的作品里最新的 limit 条。"""
    deadline = cutoff.timestamp()
    eligible = [item for item in items if int(item["createTime"]) <= deadline]
    return sorted(eligible, key=_rank)[:limit]


def _settled(top: list[Json], limit: int, oldest: int | None, ended: bool) -> bool:
    """读到末页，或者已经读到一条严格早于第 limit 名的普通作品（同一秒的要继续读）。"""
    return ended or (
        len(top) == limit and oldest is not None and oldest < int(top[-1]["createTime"])
    )


def _post(item: Json, max_video_height: int) -> Post:
    photo = bool(item.get("imagePost"))
    kind = "photo" if photo else "video"
    video = item.get("video")
    duration = video.get("duration") if isinstance(video, dict) else None
    return Post(
        id=str(item["id"]),
        url=PROFILE_URL.format(handle=item["author"]["uniqueId"]) + f"/{kind}/{item['id']}",
        photo=photo,
        published_at=datetime.fromtimestamp(int(item["createTime"]), UTC),
        description=item.get("desc") or "",
        topics=[tag["title"] for tag in item.get("challenges") or [] if tag.get("title")],
        media=[] if photo else media_candidates(item, max_video_height),
        duration_seconds=(
            duration if not photo and isinstance(duration, (int, float)) and duration > 0 else None
        ),
    )


@dataclass
class Listing:
    """一位达人的作品列表，按页面加载的顺序一页页加进来，够确定前几条时就结算。"""

    cutoff: datetime
    limit: int
    max_video_height: int = DEFAULT_MAX_VIDEO_HEIGHT
    items: dict[str, Json] = field(default_factory=dict)
    cursors: set[str] = field(default_factory=set)
    """已读到的页返回的游标，下一页的请求游标必须在这里面，保证从第一页起没有缺页。"""
    ended: bool = False
    oldest: int | None = None
    """读到的最早的普通作品的发布时间（秒）。"""

    def add(self, cursor: str, page: object) -> bool:
        """加一页，请求游标接不上已读页的不收。整页校验通过才记下，坏页不会留下一半。

        页面重载后再请求一次第一页没关系，作品按 ID 去重。格式不对时报 ValueError。
        """
        if cursor != "0" and cursor not in self.cursors:
            return False
        more, items, next_cursor = _page(page)
        works = dict(_work(item) for item in items)
        self.items.update(works)
        self.oldest = _oldest(works.values(), self.oldest)
        self.cursors.add(next_cursor)
        self.ended = self.ended or not more
        return True

    @property
    def started(self) -> bool:
        return bool(self.cursors)

    @property
    def candidate_count(self) -> int:
        return len(_top(self.items.values(), self.cutoff, self.limit))

    @property
    def settled(self) -> bool:
        top = _top(self.items.values(), self.cutoff, self.limit)
        return _settled(top, self.limit, self.oldest, self.ended)

    def posts(self) -> list[Post]:
        """前 limit 条，从新到旧。"""
        top = _top(self.items.values(), self.cutoff, self.limit)
        return [_post(item, self.max_video_height) for item in top]


def select_creator_works(
    items: Sequence[object],
    *,
    cutoff: datetime,
    limit: int,
    max_video_height: int = DEFAULT_MAX_VIDEO_HEIGHT,
) -> list[Post] | None:
    """免签名接口只回一批、不报 hasMore：不满一批就是全部作品，满一批时可能还有更早的。
    能确定前 limit 条时返回它们，不能时返回 None。格式不对时报 ValueError。"""
    if limit > CREATOR_BATCH_LIMIT:
        return None
    works = dict(_work(item) for item in items)
    top = _top(works.values(), cutoff, limit)
    ended = len(items) < CREATOR_BATCH_LIMIT
    if not _settled(top, limit, _oldest(works.values()), ended):
        return None
    return [_post(item, max_video_height) for item in top]
