import os
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from nonebot import logger
from arielbot.application.push.check_jobs import DynCheckJob, LiveCheckJob
from arielbot.domain.interfaces.repository import DynCacheRepository

#: 热表保留天数：超过这个天数的动态会被挪进归档表
_HOT_RETENTION_DAYS = 7
#: 归档表保留天数；<=0 表示不自动清理（默认），以免误删 /sd 需要回查的历史
_ARCHIVE_RETENTION_DAYS = int(os.getenv("ARIEL_ARCHIVE_RETENTION_DAYS", "0") or 0)


def register_scheduled_jobs(
    scheduler: AsyncIOScheduler,
    dyn_check_job: DynCheckJob,
    live_check_job: LiveCheckJob,
    dyn_cache_repo: DynCacheRepository,
) -> None:
    @scheduler.scheduled_job("cron", second="*/8", id="dyn_pusher", max_instances=1)
    async def _() -> None:
        await dyn_check_job.run()

    @scheduler.scheduled_job("cron", second="*/10", id="live_pusher", max_instances=1)
    async def _() -> None:
        await live_check_job.run()

    @scheduler.scheduled_job("cron", hour="3", id="dyn_archive", max_instances=1)
    async def _() -> None:
        await dyn_cache_repo.archive_old_dynamics(_HOT_RETENTION_DAYS)
        if _ARCHIVE_RETENTION_DAYS > 0:
            removed = await dyn_cache_repo.prune_archive(_ARCHIVE_RETENTION_DAYS)
            if removed:
                logger.info(
                    f"归档清理：删除 {removed} 条超过 {_ARCHIVE_RETENTION_DAYS} 天的归档动态"
                )
        hot, cold = await dyn_cache_repo.stats()
        logger.info(f"动态缓存规模：热表 {hot} 条 / 归档 {cold} 条")
