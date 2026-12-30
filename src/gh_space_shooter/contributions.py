"""Contribution graph data types, free of any network dependency."""

from typing import TypedDict


class ContributionDay(TypedDict):
    """Represents a single day's contribution data."""

    date: str
    count: int
    level: int  # 0-4 intensity level


class ContributionWeek(TypedDict):
    """Represents a week of contribution data."""

    days: list[ContributionDay]


class ContributionData(TypedDict):
    """Complete contribution graph data."""

    username: str
    total_contributions: int
    weeks: list[ContributionWeek]
