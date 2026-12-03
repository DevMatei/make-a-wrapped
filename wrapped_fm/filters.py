"""Shared helpers for skip/exclude name filters."""

from __future__ import annotations

from typing import Iterable, Optional, Set


def normalise_filter_name(value: str) -> str:
    return " ".join(str(value).casefold().split())


def build_exclude_set(exclude: Optional[Iterable[str]]) -> Set[str]:
    return {normalise_filter_name(name) for name in exclude or () if str(name).strip()}
