"""
Segment cleanup — periodically prunes old recordings based on retention policy.
"""

import asyncio
import logging
import os

from config import RECORDINGS_PATH

logger = logging.getLogger("discord_bot")


def _remove_if_present(path: str) -> None:
    """Delete *path*, tolerating its absence."""
    try:
        os.remove(path)
    except FileNotFoundError:
        pass


class SegmentCleanup:
    """Runs periodic cleanup of old audio segments."""

    def __init__(self, database, default_retention_days: int = 7):
        self.db = database
        self.default_retention_days = default_retention_days
        self._task: asyncio.Task = None

    def start(self):
        self._task = asyncio.create_task(self._cleanup_loop())
        logger.info(f"Segment cleanup started (retention={self.default_retention_days} days)")

    def stop(self):
        if self._task:
            self._task.cancel()
            logger.info("Segment cleanup stopped")

    async def _cleanup_loop(self):
        """Run cleanup every hour."""
        try:
            while True:
                logger.debug("Running scheduled cleanup cycle...")
                await self._run_cleanup()
                await asyncio.sleep(3600)  # every hour
        except asyncio.CancelledError:
            logger.debug("Cleanup loop cancelled")

    @staticmethod
    def _prune_empty_dirs(directory: str) -> None:
        """Remove empty directories up to, but not including, RECORDINGS_PATH.

        Stops on containment rather than equality: a path from outside the tree
        would never match the root and the walk would climb past it.
        """
        root = os.path.abspath(RECORDINGS_PATH)
        parent = os.path.abspath(directory)
        while parent != root and parent.startswith(root + os.sep):
            try:
                os.rmdir(parent)
            except OSError:
                return  # not empty
            parent = os.path.dirname(parent)

    async def _run_cleanup(self):
        try:
            old_segments = await self.db.get_expired_segments_per_guild(self.default_retention_days)
            if not old_segments:
                return

            deleted_ids = []
            for seg_id, file_path in old_segments:
                try:
                    _remove_if_present(file_path)
                    _remove_if_present(os.path.splitext(file_path)[0] + ".pcm")
                    deleted_ids.append(seg_id)
                    self._prune_empty_dirs(os.path.dirname(file_path))
                except OSError as e:
                    logger.warning(f"Failed to delete {file_path}: {e}")

            if deleted_ids:
                await self.db.delete_perf_logs_by_segment_ids(deleted_ids)
                await self.db.delete_favorites_by_segment_ids(deleted_ids)
                await self.db.delete_segments_by_ids(deleted_ids)
                logger.info(f"Cleanup: removed {len(deleted_ids)} old segment files")
        except Exception as e:
            logger.error(f"Cleanup error: {e}", exc_info=True)
