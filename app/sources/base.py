from typing import Protocol

from ..models import Quote


class QuoteSource(Protocol):
    name: str
    is_demo: bool

    async def fetch(self) -> list[Quote]: ...
