"""APScheduler wrapper for periodic RSS polling and daily briefing delivery."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from .config import NewswireConfig

logger = logging.getLogger(__name__)

AsyncJobCallback = Callable[[], Awaitable[None]]

POLL_JOB_ID = "newswire_poll_feeds"
DAILY_PUSH_JOB_ID = "newswire_daily_push"


class NewswireScheduler:
    """Manages background RSS polling and daily push jobs on the active asyncio loop."""

    def __init__(self, config: NewswireConfig) -> None:
        self._config = config
        self._scheduler = AsyncIOScheduler(timezone=config.tzinfo)
        self._started = False

    def configure(
        self,
        *,
        on_poll: AsyncJobCallback,
        on_daily_push: AsyncJobCallback,
    ) -> None:
        """Register or replace polling and daily push jobs according to config."""
        self._scheduler.add_job(
            on_poll,
            trigger=IntervalTrigger(
                hours=self._config.poll_interval_hours,
                timezone=self._config.tzinfo,
            ),
            id=POLL_JOB_ID,
            replace_existing=True,
            coalesce=True,
            max_instances=1,
            misfire_grace_time=300,
        )

        hm = self._config.parse_daily_push_hm()
        if hm is not None:
            hour, minute = hm
            self._scheduler.add_job(
                on_daily_push,
                trigger=CronTrigger(
                    hour=hour,
                    minute=minute,
                    timezone=self._config.tzinfo,
                ),
                id=DAILY_PUSH_JOB_ID,
                replace_existing=True,
                coalesce=True,
                max_instances=1,
                misfire_grace_time=900,
            )
        else:
            existing = self._scheduler.get_job(DAILY_PUSH_JOB_ID)
            if existing is not None:
                self._scheduler.remove_job(DAILY_PUSH_JOB_ID)

    def start(self) -> None:
        if not self._started:
            self._scheduler.start()
            self._started = True
            logger.info(
                "[newswire] Scheduler started (poll=%dh, daily_push=%s, tz=%s)",
                self._config.poll_interval_hours,
                self._config.daily_push_time or "disabled",
                self._config.timezone,
            )

    def shutdown(self) -> None:
        if self._started:
            self._scheduler.shutdown(wait=False)
            self._started = False
            logger.info("[newswire] Scheduler stopped.")

    def next_poll_time(self) -> datetime | None:
        job = self._scheduler.get_job(POLL_JOB_ID)
        return job.next_run_time if job else None

    def next_push_time(self) -> datetime | None:
        job = self._scheduler.get_job(DAILY_PUSH_JOB_ID)
        return job.next_run_time if job else None
