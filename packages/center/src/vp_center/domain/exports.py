"""交付表和排障明细。

交付表：成功达人、失败达人、待重跑达人三张工作表。每位达人只出现在一张表中，按名单顺序排列；
二维码图片放回原位置，ID 按文本保存，时间为北京时间。
排障明细：本批次的每一次尝试（采集、取链、下载）一行，CSV 带 BOM，Excel 直接打开不乱码。
"""

import csv
import math
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from io import BytesIO, StringIO
from typing import Any
from uuid import UUID

from openpyxl import Workbook
from openpyxl.cell.cell import Cell
from openpyxl.drawing.image import Image
from openpyxl.styles import Alignment, Border, Font, NamedStyle, PatternFill, Side
from openpyxl.worksheet.worksheet import Worksheet
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from vp_center.db.tables import Attempt, Task
from vp_center.domain.tables import (
    MAX_WORKS,
    Batch,
    Creator,
    CreatorStatus,
    QrCode,
    Work,
    WorkStatus,
)

BEIJING = timezone(timedelta(hours=8))

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
SUCCESS, FAILED, RETRY = "成功达人", "失败达人", "待重跑达人"
PENDING_REASONS: dict[str, str] = {
    CreatorStatus.PENDING: "批次尚未开始",
    CreatorStatus.CRAWLING: "尚未采集完成",
    CreatorStatus.DOWNLOADING: "作品尚未下载完成",
}
QR_PIXELS = 120
QR_ROW_HEIGHT = 96  # 磅，略高于图片
FONT = "微软雅黑"
_SIDE = Side(style="thin", color="AAB8C5")
BORDER = Border(left=_SIDE, right=_SIDE, top=_SIDE, bottom=_SIDE)
HEADER_FILL = PatternFill("solid", fgColor="243B53")
DIAGNOSTIC_HEADER = [
    "批次ID",
    "批次",
    "达人ID",
    "达人",
    "平台作品ID",
    "阶段",
    "轮次",
    "尝试ID",
    "尝试序号",
    "节点",
    "节点会话ID",
    "开始时间",
    "结束时间",
    "状态",
    "失败分类",
    "原因",
]


@dataclass(frozen=True)
class CreatorResult:
    creator: Creator
    works: list[Work]
    qr: bytes | None


async def load_results(session: AsyncSession, batch_id: UUID) -> list[CreatorResult]:
    creators = await session.scalars(
        select(Creator).where(Creator.batch_id == batch_id).order_by(Creator.position)
    )
    works = await session.scalars(
        select(Work).where(Work.batch_id == batch_id).order_by(Work.position)
    )
    works_of: defaultdict[UUID, list[Work]] = defaultdict(list)
    for work in works:
        works_of[work.creator_id].append(work)
    qr_codes = await session.execute(
        select(QrCode.creator_id, QrCode.content)
        .join(Creator, Creator.id == QrCode.creator_id)
        .where(Creator.batch_id == batch_id)
    )
    qr_of = dict(qr_codes.all())
    return [
        CreatorResult(creator, works_of[creator.id], qr_of.get(creator.id)) for creator in creators
    ]


async def load_attempts(session: AsyncSession, batch_id: UUID) -> Sequence[Sequence[Any]]:
    """本批次的每一次尝试，按开始时间排列。重新采集后作废的作品从任务内容里取平台 ID。"""
    query = (
        select(
            Task.creator_id,
            Creator.name,
            func.coalesce(Work.platform_id, Task.payload["platform_id"].astext),
            Task.kind,
            Attempt.run,
            Attempt.id,
            Attempt.attempt_no,
            Attempt.node_id,
            Attempt.session_id,
            Attempt.claimed_at,
            Attempt.ended_at,
            Attempt.status,
            Attempt.fail_class,
            Attempt.error,
        )
        .select_from(Attempt)
        .join(Task, Task.id == Attempt.task_id)
        .outerjoin(Creator, Creator.id == Task.creator_id)
        .outerjoin(Work, Work.id == Task.work_id)
        .where(Task.batch_id == batch_id)
        .order_by(Attempt.claimed_at, Attempt.id)
    )
    return (await session.execute(query)).all()


def build_diagnostics(batch: Batch, rows: Iterable[Sequence[Any]]) -> bytes:
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(DIAGNOSTIC_HEADER)
    for row in rows:
        writer.writerow(_csv_cell(value) for value in (batch.id, batch.name, *row))
    return output.getvalue().encode("utf-8-sig")


def _csv_cell(value: object) -> object:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value  # 防止用户输入在电子表格中被当作公式执行
    return value


def sheet_of(creator: Creator) -> str:
    match creator.status:
        case CreatorStatus.COMPLETED:
            return SUCCESS
        case CreatorStatus.FAILED | CreatorStatus.INVALID:
            return FAILED
        case _:
            return RETRY


def build_workbook(results: Sequence[CreatorResult]) -> bytes:
    workbook = Workbook()
    _register_styles(workbook)
    success = workbook.active
    assert isinstance(success, Worksheet)
    success.title = SUCCESS
    sheets = [success, workbook.create_sheet(FAILED), workbook.create_sheet(RETRY)]
    qr_rows: defaultdict[str, set[int]] = defaultdict(set)
    for sheet in sheets:
        _workbook_headers(sheet)

    by_title = {sheet.title: sheet for sheet in sheets}
    for result in results:
        creator = result.creator
        sheet = by_title[sheet_of(creator)]
        time = creator.updated_at.astimezone(BEIJING).replace(tzinfo=None)
        reason = [] if sheet is success else [creator.note or PENDING_REASONS.get(creator.status)]
        sheet.append(
            [creator.oecuid, creator.name, None, *_work_cells(result.works), *reason, time]
        )
        if result.qr:
            row_number = sheet.max_row
            try:
                image = Image(BytesIO(result.qr))
            except OSError:
                sheet.cell(row_number, 3, "二维码无法读取")
            else:
                image.width = image.height = QR_PIXELS
                sheet.add_image(image, f"C{row_number}")
                qr_rows[sheet.title].add(row_number)

    for sheet in sheets:
        widths = {"A": 26, "B": 28, "C": 22, "N": 35, "O": 28}
        if sheet is not success:
            widths.update({"O": 45, "P": 28})
        _style(sheet, header_rows=2, widths=widths)
        for column in "DFHJL":
            sheet.column_dimensions[column].width = 32
        for column in "EGIKM":
            sheet.column_dimensions[column].width = 36
        _fit_rows(sheet, qr_rows[sheet.title])

    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def _workbook_headers(sheet: Worksheet) -> None:
    works = [label for position in range(1, MAX_WORKS + 1) for label in (f"作品{position}", None)]
    reason = [] if sheet.title == SUCCESS else ["原因"]
    sheet.append(
        [
            "creator_oecuid",
            "达人名称",
            "二维码",
            *works,
            "下载成功的视频ID汇总",
            *reason,
            "最新时间",
        ]
    )
    sheet.append([None, None, None, *["链接", "状态 / 时长 / 大小 / 原因"] * MAX_WORKS])
    first, last = 4, 4 + 2 * MAX_WORKS
    for column in range(1, sheet.max_column + 1):
        if column in range(first, last, 2):
            sheet.merge_cells(start_row=1, start_column=column, end_row=1, end_column=column + 1)
        elif not first <= column < last:
            sheet.merge_cells(start_row=1, start_column=column, end_row=2, end_column=column)


def _work_cells(works: Sequence[Work]) -> list[str | None]:
    by_position = {work.position: work for work in works}
    cells: list[str | None] = []
    for position in range(1, MAX_WORKS + 1):
        work = by_position.get(position)
        cells.extend((work.url, _work_status(work)) if work else (None, None))
    ids = "\n".join(work.platform_id for work in works if work.status == WorkStatus.COMPLETED)
    return [*cells, ids or None]


def _work_status(work: Work) -> str:
    match work.status:
        case WorkStatus.SKIPPED:
            return "已跳过（图文）"
        case WorkStatus.PENDING:
            return "待下载"
        case WorkStatus.DOWNLOADING:
            return "下载中"
        case WorkStatus.ABANDONED:
            return f"已放弃：{work.error}" if work.error else "已放弃"
        case WorkStatus.COMPLETED:
            details = ["下载成功"]
            if work.duration_seconds is not None:
                details.append(f"{work.duration_seconds:g} 秒")
            if work.raw_size is not None:
                details.append(f"{work.raw_size:,} 字节")
            return " / ".join(details)
        case _:
            return work.error or "下载失败"


def _register_styles(workbook: Workbook) -> None:
    """同一工作簿只注册一次样式，避免逐单元格去重。"""
    font = Font(name=FONT, size=10, color="000000")
    alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)
    workbook.add_named_style(
        NamedStyle(
            name="导出表头",
            border=BORDER,
            font=Font(name=FONT, size=10, bold=True, color="FFFFFF"),
            alignment=Alignment(horizontal="center", vertical="center", wrap_text=True),
            fill=HEADER_FILL,
        )
    )
    for name, number_format in (
        ("导出正文", "General"),
        ("导出时间", "yyyy-mm-dd hh:mm:ss"),
        ("导出编号", "@"),
    ):
        workbook.add_named_style(
            NamedStyle(
                name=name,
                border=BORDER,
                font=font,
                alignment=alignment,
                number_format=number_format,
            )
        )
    workbook.add_named_style(
        NamedStyle(
            name="导出链接",
            border=BORDER,
            font=Font(name=FONT, size=10, color="0563C1", underline="single"),
            alignment=alignment,
        )
    )


def _style(sheet: Worksheet, header_rows: int, widths: dict[str, int]) -> None:
    sheet.sheet_view.showGridLines = False
    sheet.freeze_panes = f"D{header_rows + 1}"
    for column, width in widths.items():
        sheet.column_dimensions[column].width = width
    last = sheet.max_column
    for row_number, row in enumerate(sheet.iter_rows(), 1):
        for cell in row:
            if isinstance(cell, Cell) and cell.data_type == "f":
                cell.data_type = "s"
            if row_number <= header_rows:
                cell.style = "导出表头"
            elif cell.column == last:
                cell.style = "导出时间"
            elif cell.column in (1, 4 + 2 * MAX_WORKS):
                cell.style = "导出编号"  # ID 按文本保存
            elif isinstance(cell, Cell) and (link := _link(cell)):
                cell.hyperlink = link
                cell.style = "导出链接"
            else:
                cell.style = "导出正文"


def _link(cell: Cell) -> str | None:
    """作品链接列的地址。"""
    in_column = 4 <= cell.column < 4 + 2 * MAX_WORKS and cell.column % 2 == 0
    if in_column and isinstance(cell.value, str) and cell.value.startswith(("https://", "http://")):
        return cell.value
    return None


def _fit_rows(sheet: Worksheet, qr_rows: set[int]) -> None:
    """按换行和列宽估算行高；有二维码的行留出图片高度。"""
    for number, row in enumerate(sheet.iter_rows(), 1):
        lines = 1
        for cell in row:
            if isinstance(cell, Cell) and isinstance(cell.value, str):
                width = sheet.column_dimensions[cell.column_letter].width or 10
                lines = max(
                    lines,
                    sum(
                        math.ceil(_units(part) / width) or 1 for part in str(cell.value).split("\n")
                    ),
                )
        height = max(24, lines * 15 + 6)
        sheet.row_dimensions[number].height = min(
            409, max(height, QR_ROW_HEIGHT if number in qr_rows else 0)
        )


def _units(text: str) -> int:
    """全角字符占两个字符宽度。"""
    return sum(2 if unicodedata.east_asian_width(char) in "WF" else 1 for char in text)
