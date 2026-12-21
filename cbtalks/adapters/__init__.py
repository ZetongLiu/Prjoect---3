from __future__ import annotations

from typing import Callable

from ..models import Item
from . import feeds, lists, pages
from .base import Context, ShapeError

ADAPTERS: dict[str, Callable[[Context], list[Item]]] = {
    "fed": feeds.fed,
    "boe": feeds.boe,
    "ecb": feeds.ecb,
    "boc": feeds.boc,
    "bundesbank": pages.bundesbank,
    "bancaditalia": pages.bancaditalia,
    "rbi": pages.rbi,
    "banxico": pages.banxico,
    "banque_de_france": pages.banque_de_france,
    "boj": pages.boj,
    "pboc": pages.pboc,
    "bcra": pages.bcra,
    "bcb": lists.bcb,
    "cbr": lists.cbr,
    "bok": lists.bok,
    "tcmb": lists.tcmb,
    "sarb": lists.sarb,
    "bank_indonesia": lists.bank_indonesia,
    "rba": lists.rba,
}

__all__ = ["ADAPTERS", "Context", "ShapeError"]
