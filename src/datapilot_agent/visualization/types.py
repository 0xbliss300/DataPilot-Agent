"""仅传递数据和有限的图形枚举，不允许模型指定浏览器配置。"""
from typing import TypedDict


class Series(TypedDict):
    name: str
    column: int
    rows: list[int | None]
    raw: list[int | None | tuple]
    text: list[str]


class Chart(TypedDict):
    title: str
    kind: str
    unit: str
    type: str
    labels: list[str]
    series: list[Series]
