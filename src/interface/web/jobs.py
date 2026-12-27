"""PublishJobRunner — 수동 발행을 백그라운드 스레드에서 실행 (브라우저 1개라 동시에 1건만)."""
from __future__ import annotations

import logging
import threading
import uuid
from collections import OrderedDict
from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum
from typing import Callable, Protocol

from src.application.use_cases.publish_selected_post import ManualPublishResult

logger = logging.getLogger(__name__)

MAX_RECENT_JOBS = 20


class JobState(Enum):
    RUNNING = "running"
    DONE = "done"


@dataclass(frozen=True)
class PublishJob:
    job_id: str
    row_index: int
    state: JobState
    started_at: datetime
    finished_at: datetime | None = None
    result: ManualPublishResult | None = None
    progress: tuple[int, int] | None = None
    kind: str = "publish"  # publish | draft | generate | revise | login | photos


class PhotoTask(Protocol):
    def __call__(
        self, row_index: int, *, progress: Callable[[int, int], None],
    ) -> ManualPublishResult: ...


class PublishJobRunner:
    """발행·임시저장 시험·글 생성·수정 발행은 브라우저·시트를 함께 쓰므로 동시에 1건만 돈다."""

    def __init__(
        self,
        publish: Callable[[int], ManualPublishResult],
        draft: Callable[[int], ManualPublishResult] | None = None,
        generate: Callable[[int], ManualPublishResult] | None = None,
        revise: Callable[[int], ManualPublishResult] | None = None,
        login: Callable[[int], ManualPublishResult] | None = None,
        photos: PhotoTask | None = None,  # AI 사진 미리 만들기(#20)
    ):
        tasks = {"publish": publish, "draft": draft, "generate": generate, "revise": revise,
                 "login": login}
        self._photos = photos
        self._tasks = {kind: task for kind, task in tasks.items() if task is not None}
        self._jobs: OrderedDict[str, PublishJob] = OrderedDict()
        self._events: dict[str, threading.Event] = {}
        self._active_id: str | None = None
        self._mutex = threading.Lock()

    def enabled(self, kind: str) -> bool:
        return self._photos is not None if kind == "photos" else kind in self._tasks

    def submit(self, row_index: int, kind: str = "publish") -> str | None:
        """작업 시작. 이미 실행 중인 작업이 있으면 None."""
        with self._mutex:
            if self._active_id is not None:
                return None
            job = PublishJob(
                uuid.uuid4().hex, row_index, JobState.RUNNING, datetime.now(), kind=kind,
            )
            self._jobs[job.job_id] = job
            self._events[job.job_id] = threading.Event()
            self._active_id = job.job_id
            while len(self._jobs) > MAX_RECENT_JOBS:
                old_id, _ = self._jobs.popitem(last=False)
                self._events.pop(old_id, None)
        worker = threading.Thread(
            target=self._run, args=(job,), name=f"publish-{row_index}", daemon=True,
        )
        worker.start()
        return job.job_id

    def get(self, job_id: str) -> PublishJob | None:
        with self._mutex:
            return self._jobs.get(job_id)

    def active_job(self) -> PublishJob | None:
        with self._mutex:
            return self._jobs.get(self._active_id) if self._active_id else None

    def recent(self) -> list[PublishJob]:
        with self._mutex:
            return list(reversed(self._jobs.values()))

    def wait(self, job_id: str, timeout: float) -> PublishJob | None:
        event = self._events.get(job_id)
        if event:
            event.wait(timeout)
        return self.get(job_id)

    def _run(self, job: PublishJob) -> None:
        try:
            if job.kind == "photos" and self._photos is not None:
                def progress(number: int, total: int) -> None:
                    with self._mutex:
                        self._jobs[job.job_id] = replace(job, progress=(number, total))

                result = self._photos(job.row_index, progress=progress)
            else:
                result = self._tasks[job.kind](job.row_index)
        except Exception as e:
            if job.kind == "photos":
                logger.warning("사진 준비 오류: row=%s", job.row_index)
                result = ManualPublishResult.failed(job.row_index, "사진 준비 오류")
            else:
                logger.exception(f"수동 발행 작업 예외: row={job.row_index}")
                result = ManualPublishResult.failed(job.row_index, f"{type(e).__name__}: {e}")
        with self._mutex:
            self._jobs[job.job_id] = replace(
                job, state=JobState.DONE, finished_at=datetime.now(), result=result,
            )
            self._active_id = None
            event = self._events.get(job.job_id)
        if event:
            event.set()
