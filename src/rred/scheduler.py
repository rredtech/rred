from __future__ import annotations

import asyncio
import logging
import zlib

from .fetchers import FetchError
from .prune import prune
from .service import Service
from .store import now

log = logging.getLogger(__name__)


async def _sleep(stop: asyncio.Event, seconds: float) -> None:
    try:
        await asyncio.wait_for(stop.wait(), timeout=seconds)
    except TimeoutError:
        pass


def is_due(svc: Service, sub: dict, key: str) -> bool:
    cfg = svc.cfg.schedule
    state = svc.store.feed_state(sub["name"], key)
    if not state or not state.get("last_attempt"):
        return True
    # Stable per-feed jitter so all feeds don't fire at once.
    jitter = zlib.crc32(f"{sub['name']}:{key}".encode()) % max(cfg.jitter_s, 1)
    wait = sub["interval_min"] * 60 + jitter
    if state["fail_count"]:
        wait = max(wait, min(wait * 2 ** (state["fail_count"] - 1), cfg.max_backoff_min * 60))
    return now() - state["last_attempt"] >= wait


async def scheduler_loop(svc: Service, stop: asyncio.Event) -> None:
    log.info("scheduler started")
    while not stop.is_set():
        for sub in svc.store.list_subs():
            if not sub["scheduled"]:
                continue
            for key in sub["sorts"]:
                if stop.is_set():
                    return
                if not is_due(svc, sub, key):
                    continue
                try:
                    await svc.refresh(sub["name"], key)
                except FetchError as e:
                    log.warning("scheduled r/%s %s failed: %s", sub["name"], key, e)
                except Exception:  # noqa: BLE001
                    log.exception("scheduled r/%s %s crashed", sub["name"], key)
        await _sleep(stop, 15)


async def media_loop(svc: Service, stop: asyncio.Event) -> None:
    stopper = asyncio.create_task(stop.wait())
    try:
        while not stop.is_set():
            svc.media_wakeup.clear()
            try:
                while not stop.is_set() and await svc.media.run_pending() > 0:
                    pass
            except Exception:  # noqa: BLE001
                log.exception("media worker crashed")
            waiter = asyncio.create_task(svc.media_wakeup.wait())
            await asyncio.wait([waiter, stopper], timeout=120, return_when=asyncio.FIRST_COMPLETED)
            waiter.cancel()
    finally:
        stopper.cancel()


async def prune_loop(svc: Service, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            await asyncio.to_thread(prune, svc.cfg, svc.store)
        except Exception:  # noqa: BLE001
            log.exception("prune failed")
        await _sleep(stop, svc.cfg.schedule.prune_interval_min * 60)
