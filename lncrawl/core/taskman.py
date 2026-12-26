from __future__ import annotations

from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor, as_completed, wait
from queue import Empty, SimpleQueue
from threading import Condition, Event, Lock, Semaphore, Thread
from typing import (
    Any,
    Callable,
    Dict,
    Generator,
    Iterable,
    List,
    Optional,
    Sequence,
    Set,
    Tuple,
    TypeVar,
)

from tqdm import tqdm

from ..context import ctx
from ..exceptions import AbortedException

T = TypeVar("T")
R = TypeVar("R")

_resolver = Semaphore(1)


class TaskManager:
    def __init__(
        self,
        workers: Optional[int] = None,
        signal: Optional[Event] = None,
    ) -> None:
        """A helper class for task queueing and parallel task execution.
        It is being used as a superclass of the Crawler.

        Args:
        - workers (int, optional): Number of concurrent workers to expect. Default: 5.
        """
        self.signal = signal or Event()
        self._bars: Set[tqdm] = set()
        self._futures: Set[Future] = set()
        self.init_executor(workers)

    @property
    def executor(self) -> ThreadPoolExecutor:
        return self._executor

    @property
    def futures(self) -> List[Future]:
        return list(self._futures)

    @property
    def workers(self):
        return self._executor._max_workers

    def close(self) -> None:
        self.shutdown()
        for bar in self._bars:
            bar.close()

    def shutdown(self, wait=False):
        ctx.logger.debug("Shutting down taskmanager")
        self.cancel_futures(self._futures)
        if hasattr(self, "_executor"):
            self._submit = None
            self._executor.shutdown(wait)

    def init_executor(self, workers: Optional[int] = None, *args: Any, **kwargs: Any):
        """Initializes a new executor.

        If the number of workers are not the same as the current executor,
        it will shutdown the current executor, and cancel all pending tasks.

        Args:
        - workers (int, optional): Number of concurrent workers to expect. Default: 5.

        Extra arguments are accepted and ignored: a downloaded user source may still
        pass the rate limit this used to take, and a TypeError here makes that source
        vanish from the index rather than fail loudly.
        """
        if not self._futures:
            self._futures = set()

        self.close()  # cleanup previous initialization

        self._executor = ThreadPoolExecutor(
            max_workers=workers or 1,
            thread_name_prefix="lncrawl_scraper",
        )

        self._submit = self._executor.submit
        setattr(self._executor, "submit", self.submit_task)

    def submit_task(self, fn: Callable[..., T], *args, **kwargs) -> Future[T]:
        """Submits a callable to be executed with the given arguments.

        Schedules the callable to be executed as fn(*args, **kwargs) and returns
        a Future instance representing the execution of the callable.

        Returns:
            A Future representing the given call.
        """
        if not self._submit:
            raise Exception("No executor is available")

        f = self._submit(fn, *args, **kwargs)
        self._futures.add(f)
        f.add_done_callback(self._futures.remove)

        return f

    def progress_bar(
        self,
        iterable: Optional[Iterable[T]] = None,
        unit: Optional[str] = None,
        desc: Optional[str] = None,
        total: Optional[float] = None,
        disable: Optional[bool] = None,
    ):
        if not ctx.logger.progress_bar:
            disable = True
        elif disable is None:
            disable = False

        if not disable:
            # Since we are showing progress bar, it is not good to
            # resolve multiple list of futures at once
            if not _resolver.acquire(True, 30):
                pass

        bar = (
            tqdm(
                iterable=iterable,
                disable=disable,
                desc=desc or "",
                unit=unit or "item",
            )
            if iterable
            else tqdm(
                total=total or 0,
                disable=disable,
                desc=desc or "",
                unit=unit or "item",
            )
        )

        original_close = bar.close
        self._bars.add(bar)

        def extended_close() -> None:
            self._bars.discard(bar)
            if not bar.disable:
                _resolver.release()
            original_close()

        bar.close = extended_close  # type: ignore
        return bar

    def cancel_futures(self, futures: Iterable[Future[T]]) -> None:
        """Cancels all the future that are not yet done.

        Args:
            futures: A iterable list of futures to cancel.
        """
        if not futures:
            return
        for future in list(futures):
            if not future.done():
                future.cancel()

    def resolve(
        self,
        futures: Iterable[Future[T]],
        disable_bar: Optional[bool] = None,
        desc: Optional[str] = None,
        unit: Optional[str] = None,
        fail_fast: bool = False,
        signal: Optional[Event] = None,
        timeout: Optional[float] = None,
    ) -> Generator[Optional[T], None, None]:
        """Create a generator output to resolve the futures.

        Args:
            futures: A iterable list of futures to resolve.
            disable_bar: Hides the progress bar if True.
            desc: The progress bar description
            unit: The progress unit name
            fail_fast: Fail on first error
            signal: The abort signal
        """
        futures = list(futures)
        if not futures:
            return

        if not signal:
            signal = self.signal
        assert signal

        bar = self.progress_bar(
            total=len(futures),
            desc=desc,
            unit=unit,
            disable=disable_bar,
        )
        try:
            for future in as_completed(futures, timeout):
                if signal.is_set():
                    return  # canceled
                if fail_fast:
                    yield future.result(timeout)
                    bar.update()
                    continue
                try:
                    yield future.result(timeout)
                except KeyboardInterrupt:
                    signal.set()
                    raise
                except Exception as e:
                    bar.write(repr(e))
                    yield None
                finally:
                    bar.update()
        except KeyboardInterrupt:
            signal.set()
            raise
        finally:
            Thread(
                target=self.cancel_futures,
                kwargs=dict(futures=futures),
                # daemon=True,
            ).start()
            bar.close()

    def resolve_bounded(
        self,
        items: Sequence[T],
        submit: Callable[[T], Future[R]],
        *,
        desc: str,
        unit: str,
        fail_fast: bool = False,
        drain_on_exit: bool = False,
    ) -> Generator[Tuple[T, Optional[R], bool], None, None]:
        """Yield (item, result, failed) while keeping only a small queue ahead of the workers."""
        if not items:
            return

        pending: Dict[Future[R], T] = {}
        pending_lock = Lock()
        finished: SimpleQueue[Future[R]] = SimpleQueue()
        remaining = iter(items)
        window = 2 * self.workers
        first_error: Optional[BaseException] = None

        def on_done(fut: Future[R]) -> None:
            nonlocal first_error
            exc = fut.exception() if fail_fast and not fut.cancelled() else None
            if exc is not None:
                # Signaling can immediately make an earlier submission fail with an abort.
                with pending_lock:
                    if first_error is not None:
                        return
                    first_error = exc
                self.signal.set()
                with pending_lock:
                    to_cancel = [f for f in pending if f is not fut and not f.done()]
                for f in to_cancel:
                    f.cancel()
            finished.put(fut)

        def refill() -> None:
            while len(pending) < window and not self.signal.is_set():
                try:
                    item = next(remaining)
                except StopIteration:
                    break
                future = submit(item)
                with pending_lock:
                    pending[future] = item
                future.add_done_callback(on_done)

        bar = self.progress_bar(total=len(items), desc=desc, unit=unit)
        original_exc: Optional[BaseException] = None
        try:
            refill()
            while pending and not self.signal.is_set():
                # An external cancellation may arrive while all requests are blocked.
                try:
                    future = finished.get(timeout=0.25)
                except Empty:
                    continue
                if self.signal.is_set():
                    break
                with pending_lock:
                    item = pending.pop(future)
                failed = False
                try:
                    result = future.result()
                except Exception as exc:
                    if fail_fast:
                        self.signal.set()
                        raise
                    bar.write(repr(exc))
                    result = None
                    failed = not future.cancelled()
                try:
                    yield item, result, failed
                finally:
                    bar.update()
                refill()

            if fail_fast:
                with pending_lock:
                    if first_error is not None:
                        raise first_error
                return

            # Cancellation stops reporting results, but completed errors still count.
            for future, item in pending.items():
                if future.done() and not future.cancelled() and future.exception() is not None:
                    yield item, None, True
        except BaseException as exc:
            original_exc = exc
            if isinstance(exc, KeyboardInterrupt):
                self.signal.set()
            raise
        finally:
            if (fail_fast or drain_on_exit) and (original_exc is not None or pending):
                self.signal.set()
            cleanup_errors: List[Exception] = []
            try:
                self.cancel_futures(pending)
            except Exception as exc:
                cleanup_errors.append(exc)
            if drain_on_exit and pending:
                try:
                    active = [f for f in pending if not f.done() and not f.cancel()]
                    if active:
                        wait(active)
                except Exception as exc:
                    cleanup_errors.append(exc)
            try:
                bar.close()
            except Exception as exc:
                cleanup_errors.append(exc)
            if cleanup_errors:
                if original_exc is not None:
                    for err in cleanup_errors:
                        ctx.logger.debug("Suppressed cleanup error after failure: %r", err)
                else:
                    raise cleanup_errors[0]

    def resolve_ordered_bounded(
        self,
        items: Sequence[T],
        submit: Callable[[T], Future[R]],
        *,
        desc: str,
        unit: str,
        window: Optional[int] = None,
        signal: Optional[Event] = None,
    ) -> Generator[Tuple[T, R], None, None]:
        """Yield (item, result) in input order while bounding pending + unconsumed completions."""
        if not items:
            return

        stop_signal = signal or self.signal
        max_in_flight = max(1, window if window is not None else 2 * self.workers)
        in_flight: deque[Tuple[T, Future[R]]] = deque()
        remaining = iter(items)
        ready = Condition()
        in_flight_lock = Lock()
        failed_early = False

        def on_done(fut: Future[R]) -> None:
            nonlocal failed_early
            if not fut.cancelled() and fut.exception() is not None:
                failed_early = True
                with in_flight_lock:
                    seen_fut = False
                    to_cancel = []
                    for _, f in in_flight:
                        if f is fut:
                            seen_fut = True
                            continue
                        if seen_fut and not f.done():
                            to_cancel.append(f)
                for f in to_cancel:
                    f.cancel()
            with ready:
                ready.notify_all()

        def refill() -> None:
            while len(in_flight) < max_in_flight and not stop_signal.is_set() and not failed_early:
                try:
                    item = next(remaining)
                except StopIteration:
                    break
                future = submit(item)
                with in_flight_lock:
                    in_flight.append((item, future))
                future.add_done_callback(on_done)

        bar = self.progress_bar(total=len(items), desc=desc, unit=unit)
        original_exc: Optional[BaseException] = None
        try:
            refill()
            while in_flight:
                if stop_signal.is_set():
                    raise AbortedException()
                item, future = in_flight[0]
                while not future.done():
                    if stop_signal.is_set():
                        raise AbortedException()
                    with ready:
                        if not future.done():
                            ready.wait(timeout=0.25)
                if stop_signal.is_set():
                    raise AbortedException()
                with in_flight_lock:
                    in_flight.popleft()
                result = future.result()
                del future
                try:
                    yield item, result
                finally:
                    del result
                    bar.update()
                refill()
        except BaseException as exc:
            original_exc = exc
            if isinstance(exc, KeyboardInterrupt):
                stop_signal.set()
            raise
        finally:
            with in_flight_lock:
                leftover = [f for _, f in in_flight]
                in_flight.clear()
            cleanup_errors: List[Exception] = []
            try:
                self.cancel_futures(leftover)
            except Exception as exc:
                cleanup_errors.append(exc)
            try:
                bar.close()
            except Exception as exc:
                cleanup_errors.append(exc)
            if cleanup_errors:
                if original_exc is not None:
                    for err in cleanup_errors:
                        ctx.logger.debug("Suppressed cleanup error after failure: %r", err)
                else:
                    raise cleanup_errors[0]

    def resolve_futures(
        self,
        futures: Iterable[Future[T]],
        disable_bar: Optional[bool] = None,
        desc: Optional[str] = None,
        unit: Optional[str] = None,
        fail_fast: bool = False,
        signal: Optional[Event] = None,
        timeout: Optional[float] = None,
    ):
        """Wait for the futures to be done.

        Args:
            futures: A iterable list of futures to resolve.
            disable_bar: Hides the progress bar if True.
            desc: The progress bar description
            unit: The progress unit name
            fail_fast: Fail on first error
            signal: The abort signal
        """

        return list(
            self.resolve(
                futures=futures,
                disable_bar=disable_bar,
                desc=desc,
                unit=unit,
                fail_fast=fail_fast,
                signal=signal,
                timeout=timeout,
            )
        )

    def as_completed(
        self,
        disable_bar: Optional[bool] = None,
        desc: Optional[str] = None,
        unit: Optional[str] = None,
        fail_fast: bool = False,
        signal: Optional[Event] = None,
        timeout: Optional[float] = None,
    ):
        """Wait for the futures in this task manager to be done.

        Args:
            disable_bar: Hides the progress bar if True.
            desc: The progress bar description
            unit: The progress unit name
            fail_fast: Fail on first error
            signal: The abort signal
        """
        return list(
            self.resolve(
                futures=self._futures,
                disable_bar=disable_bar,
                desc=desc,
                unit=unit,
                fail_fast=fail_fast,
                signal=signal,
                timeout=timeout,
            )
        )
