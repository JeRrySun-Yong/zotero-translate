"""Pipeline model client: every model request of a paper task goes through here.

It calls an OpenAI-compatible chat completions endpoint with the configured
model, reasoning effort, temperature and timeout, and caps the number of
requests in flight with the endpoint's budget, shared by the whole paper
task (``zotero_translate.endpoint``).

Reliability (ADR 0002):

- The request timeout bounds the whole request, from sending it to reading
  the last byte of the response (see ``_post``). A send that runs past it
  is cancelled; its slot comes back once its connection has closed.
- Network errors, timeouts, HTTP 400, 429 and 5xx, empty content, a
  content that is not a string and
  answers the caller's ``validate`` rejects are retried, at most
  ``max_retries`` times. Other HTTP errors (e.g. 401, 403) fail at once.
  When the attempts are used up, ``complete`` raises ``ModelCallError`` with
  a readable Chinese reason and a failure category: ``permanent`` for HTTP
  401 and 403 (the key), ``retryable`` for everything else.
- Before the n-th resend, a network error (the endpoint cannot be reached,
  or the connection breaks before an answer; not a timeout, not an HTTP
  status) waits ``connection_retry_seconds[n - 1]``, by default 5, 15 and 45
  seconds; every other retried failure waits ``retry_backoff_seconds`` and
  then twice as long each time, by default 1, 2 and 4 seconds. The network
  waits together outlast a network outage of about a minute, which failed
  two papers of the closure-02 run (2026-10-28 18:22) under the 1, 2 and 4
  seconds that suit an overloaded endpoint. The number of attempts is the
  same for every kind of failure.
- HTTP 400 is retried because the relay endpoint answered a valid request
  with 400 once and the same request succeeded when the paper was submitted
  again (closure-01 run2, MaLiang page 7).
- The reason of an HTTP error, in the retry warning and in the final
  ``ModelCallError``, carries the first ``ERROR_BODY_CHARACTERS``
  characters of the response body on one line, so that the task log shows
  why the endpoint refused. A body can echo the request, so before it is
  cut, the API key of this client and of its fallback is replaced with
  ``[redacted]``; HTTP 401 and 403, which are about the key, carry no body
  at all. The request headers are never logged.
- An answer is redacted as it arrives (M4 ticket 17): what a send returns
  goes through ``_redact`` before the caller's ``validate`` sees it, before it
  is cached and before it is returned, so an answer that echoes the key
  (and passes ``validate``) reaches the cache, the task report and the
  caller with ``[redacted]`` in its place. ``_redact`` is the one of the
  client that started the request, which knows the keys of both endpoints
  (flash and its fallback argon), so it holds for a request forwarded to
  argon and for either send of a hedged request; plain, streamed (the joined
  content) and hedged requests alike. An answer without a key is unchanged.
  The connection test redacts its own text (``check_connection``).
- The error of the caller's ``validate`` is cleaned again, on its own (M4
  ticket 16), as a second line of defence: its text can hold the answer's
  words, and the rejection carries parts of them. Before the text goes into
  the retry warning, the final ``ModelCallError`` or the saved
  ``rejections``, the keys in it read ``[redacted]`` (``_scrub``); the
  rejection keeps its class and attributes, and so do the parts of the answer
  it carries (the glosses of a rejected gloss rewrite, the verdicts of a
  rejected review: the caller takes them back from ``rejections`` and they
  reach the task report), but the keys in all of them, in its message, its
  attributes (strings, and strings inside lists, tuples, sets, dicts and
  dataclasses) and the exceptions it was raised from or while handling, read
  ``[redacted]``. This holds for plain, streamed and hedged requests alike.
- Successful answers (those ``validate`` accepts) are cached on disk, keyed by
  a hash of the whole request body, which includes the model name. The cache
  directory is shared by all paper tasks, so a resubmitted paper reuses every
  answer that succeeded before. What is cached is the redacted answer; an
  entry written before ticket 17 is not cleaned.

Two endpoints (ADR 0004): ``PipelineModels`` holds a client for flash and
one for argon. A flash request that is not hedged (hedging off, another
request kind, one endpoint for both) and whose attempts time out twice in a
row sends its remaining attempts to argon (its ``fallback``):

- Only timeouts count; any other failed attempt (HTTP 400, 429 or 5xx, a
  network error, empty content, a rejected answer) sets the count back to 0.
- A forwarded request stays on argon, and its attempts stay ``1 +
  max_retries`` in total. Argon's attempts take a slot of argon's
  endpoint budget, which all argon requests share.
- A forwarded answer is cached under the flash request, so a resubmitted
  paper finds it without sending anything. A cache entry names the endpoint
  role and model that gave the answer.

Hedging (M3 ticket 15, ADR 0004; spec section 8): a flash client with a
``hedge_after_seconds`` and a fallback on another endpoint hedges its
translation batches and reviews (``HEDGED_KINDS``) instead of forwarding
after two timeouts. One coordinator per logical request (``_Hedged``)
numbers the sends and judges them:

- A flash send that has run ``hedge_after_seconds`` since it went out (its
  slot taken) with no end gets one copy sent to argon. The copy waits for a
  slot of argon's budget, never flash's; if the flash send has ended by the
  time a slot is free, the copy is not sent. At most 2 sends of a request
  are in flight; argon sends get no copy.
- The first answer that passes ``validate`` wins: the other send is
  cancelled at once (recorded ``cancelled_for_winner``), and only the winner
  is cached, under the flash request's key. A send whose answer arrives
  later loses even if valid. ``validate`` runs on each send's own thread;
  its state must not be shared between sends (see ``ModelCallError.rejections``).
- After a flash send times out, the next send goes to argon, and so do the
  rest. A send that fails while the other is still in flight waits for it;
  only when none is in flight does the next send go out, after the usual
  wait. Every send, copies included, counts towards the ``1 +
  max_retries`` sends of the request.
- An HTTP error that no resend fixes (e.g. 401, 403, 404) sends nothing
  more. When every send has failed, a credential error (HTTP 401, 403) is
  the request's error; else the error of the last send by number.

A copy's record has ``hedge`` true.

One budget per endpoint (spec section 7): when flash and argon have the
same address and API key, they are one endpoint and share one budget, of
flash's concurrency setting; argon's own setting is ignored, and the log
says so. The engine's own concurrency still comes from flash's setting.

Streamed requests (M4 ticket 12): with ``settings.stream`` (a user
profile's setting, ``ZT_STREAM=1``; off for the built-in profile, whose
request bodies and cache keys stay as they were), the body asks for
``"stream": true`` and the answer is the stream's content deltas, joined
(``_streamed_content``); thinking deltas are not read. The endpoint reads
the whole stream as it reads a plain body, so the request timeout, a
cancel, a hedge's winner and closing the client end a stream in flight as
they end any send. A stream that ends without a ``finish_reason`` broke off,
and one with an ``event: error`` failed on the way; both are retried like
an unparseable answer (recorded ``invalid_answer``).
Why: Command Code's DeepSeek Fast answers a plain request that thinks
longer than about 125 seconds with HTTP 524 (ticket 03).

Closing a client cancels its sends in flight (a failed paper task does not
wait for its algorithm requests to time out); they raise ``SendCancelled``.

Connection test (M4 ticket 02, ADR 0005): ``check_connection`` sends a
model profile's one small request, with the paper task's parameters, and
tells the outcome apart (succeeded, unreachable, unauthorized, model not
found, timeout, unparseable, another HTTP error).

Request latency records (spec section 7, ``zotero_translate.request_log``):
with a ``request_log``, every send gets a record when it ends, and so does
every answer from the cache. A send's time is counted from the moment it
goes out, after its concurrency slot is taken, to its end; the wait for the
slot is recorded on its own.
"""

from __future__ import annotations

import copy
import dataclasses
import hashlib
import json
import logging
import os
import queue
import re
import threading
import time
from dataclasses import dataclass
from dataclasses import replace
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

import httpx

from zotero_translate.endpoint import Endpoint
from zotero_translate.request_log import KIND_STAGES
from zotero_translate.request_log import RequestLog
from zotero_translate.settings import ModelSettings
from zotero_translate.settings import PipelineSettings
from zotero_translate.settings import base_url_problem

logger = logging.getLogger(__name__)

Validator = Callable[[str], object]


class ModelCallError(Exception):
    """A model request failed for good; the message is a readable Chinese reason.

    ``answered`` is True when at least one attempt got an answer that the
    caller's ``validate`` rejected, i.e. the endpoint did answer.

    ``category`` is the failure category (spec section 1): ``permanent`` for
    a credential error (HTTP 401, 403), which a rerun of the paper task
    cannot fix; ``retryable`` for every other failure.

    ``rejections`` are the exceptions the caller's ``validate`` raised, one
    per rejected answer, in the order of the sends' numbers (not of their
    ends, which can differ when a request is hedged). A caller that falls
    back on its judgement of a rejected answer takes it from here, never
    from state its ``validate`` shares between calls.
    """

    def __init__(
        self,
        message: str,
        answered: bool = False,
        category: str = "retryable",
        rejections: list[Exception] | None = None,
    ):
        super().__init__(message)
        self.answered = answered
        self.category = category
        self.rejections = list(rejections or [])


# Consecutive timeouts after which a flash request goes to argon (ADR 0004).
FORWARD_AFTER_TIMEOUTS = 2
# The request kinds a flash client hedges (ADR 0004, M3 ticket 15).
HEDGED_KINDS = ("translation_batch", "review")
ERROR_BODY_CHARACTERS = 200  # of an HTTP error's response body, in its reason
REDACTED = "[redacted]"  # replaces an API key echoed in an error response
_SCRUB_DEPTH = 12  # how deep into containers a rejection's data is scrubbed


class _RetryableError(Exception):
    """One attempt failed in a way that a resend may fix."""


class _Timeout(_RetryableError):
    """One attempt ran past the request timeout."""


class _NetworkError(_RetryableError):
    """One attempt could not reach the endpoint, or lost the connection before an answer."""


class _HttpError(_RetryableError):
    """One attempt got an HTTP error status that a resend may fix (400, 429, 5xx)."""


class _Rejected(_RetryableError):
    """The caller's ``validate`` rejected the answer; ``rejection`` is what it raised."""

    def __init__(self, message: str, rejection: Exception):
        super().__init__(message)
        self.rejection = rejection


class _GaveUp(Exception):
    """A hedged copy gave up waiting for a slot: it was never sent."""


@dataclass
class _SendTiming:
    """One send's timing for its record (``zotero_translate.request_log``)."""

    started_at: float | None = None  # wall clock, as the send goes out after its slot
    slot_wait_seconds: float = 0.0  # waiting for a concurrency slot
    seconds: float = 0.0  # from going out to the end
    http_status: int | None = None  # once a response arrived
    sent: float = 0.0  # monotonic clock as the send goes out; not recorded


class ModelClient:
    """One endpoint's client: its model, its concurrency limit, the cache and the retries.

    ``fallback`` is the client that takes over a request after
    ``FORWARD_AFTER_TIMEOUTS`` timeouts in a row (with hedging, after one
    timeout, and that gets the copies); None never forwards.
    ``role`` (``flash`` or ``argon``) names the endpoint in the request
    records, which go to ``request_log``; None records nothing.
    ``endpoint`` holds the HTTP client and the concurrency budget; by default
    the client has one of its own, with ``settings.concurrency`` slots.
    ``hedge_after_seconds`` turns hedging on (see the module docstring); it
    takes effect only with a ``fallback`` on another endpoint.
    """

    def __init__(
        self,
        settings: ModelSettings,
        fallback: ModelClient | None = None,
        role: str | None = None,
        request_log: RequestLog | None = None,
        endpoint: Endpoint | None = None,
        hedge_after_seconds: float | None = None,
    ):
        self.settings = settings
        self.fallback = fallback
        self.hedge_after_seconds = hedge_after_seconds
        self.role = role
        self.request_log = request_log
        self.endpoint = endpoint if endpoint is not None else Endpoint(settings)
        self._cache = ResponseCache(settings.cache_dir) if settings.cache_dir else None
        self._lock = threading.Lock()
        self._in_flight = 0  # this client's sends whose connection has not ended
        self.request_count = 0  # HTTP requests sent to this endpoint, resends included
        self.timeout_count = 0  # of those, the ones that ran past the request timeout
        self.cache_hits = 0
        self.retry_count = 0
        self.max_in_flight = 0
        self.forwarded_pages: list[int | None] = []  # one per request sent on to ``fallback``
        self.hedge_count = 0  # copies sent to ``fallback`` for this client's slow sends (not those given up)
        self._reasoning_effort_unsupported = False

    @property
    def model(self) -> str:
        return self.settings.model

    @property
    def concurrency(self) -> int:
        """The size of the endpoint's budget, which another client may share."""
        return self.endpoint.concurrency

    def complete(
        self,
        messages: list[dict],
        validate: Validator | None = None,
        page: int | None = None,
        kind: str | None = None,
    ) -> str:
        """Return the stripped message content of one chat completion.

        ``validate(content)`` raises if the content is unusable (e.g. it does
        not parse); such an answer is retried like a failed request and is
        never cached. ``page`` (1-based) is where the request comes from; the
        task report lists it when the request is forwarded. ``kind`` is the
        request kind of its records (``request_log.KINDS``).
        """
        body = self._body(messages)
        key = ResponseCache.key(body)
        log = self.request_log
        request = log.new_request() if log is not None else None
        # The stage the request belongs to: by its kind for the engine's
        # requests, else the paper task's stage as the request starts.
        stage = KIND_STAGES.get(kind, log.stage) if log is not None else None

        def record(
            endpoint: str | None,
            model: str,
            send: int | None,
            timing: _SendTiming,
            result: str,
            hedge: bool = False,
        ) -> None:
            if log is not None:
                log.append(
                    request=request,
                    kind=kind,
                    stage=stage,
                    page=page,
                    send=send,
                    endpoint=endpoint,
                    model=model,
                    hedge=hedge,
                    started_at=timing.started_at,
                    slot_wait_seconds=round(timing.slot_wait_seconds, 3),
                    seconds=round(timing.seconds, 3),
                    result=result,
                    http_status=timing.http_status,
                )

        if self._cache is not None:
            cached = self._cache.entry(key)
            if cached is not None:
                with self._lock:
                    self.cache_hits += 1
                # The endpoint that answered (a forwarded answer is argon's);
                # an entry from before the records says nothing: this client.
                record(
                    cached.get("endpoint", self.role),
                    cached.get("model", self.model),
                    None,
                    _SendTiming(started_at=time.time()),
                    "cache_hit",
                )
                return cached["content"]
        if self._hedges(kind):
            return _Hedged(self, messages, validate, page, key, record).run()
        attempts = 1 + self.settings.max_retries
        answered = False
        rejections: list[Exception] = []
        target, target_body = self, body
        timeouts_in_a_row = 0
        forwarded_from = None  # the attempt number of the first attempt on the fallback
        for attempt in range(1, attempts + 1):
            timing = _SendTiming()
            try:
                try:
                    # Redacted as it arrives: the check, the cache and the
                    # caller get no answer with a key in it (also the other
                    # endpoint's, when the request was forwarded: ``self``
                    # knows both).
                    content = self._redact(target._send(target_body, timing))
                except ModelCallError as e:  # an HTTP error no resend fixes
                    record(target.role, target.model, attempt, timing, "http_error")
                    e.rejections = rejections  # e.g. the gloss rewrite keeps what passed
                    raise
                except _RetryableError:  # recorded below
                    raise
                except BaseException:
                    # Anything else (e.g. a closed client) still ends a send
                    # that went out; the error propagates unchanged.
                    if timing.started_at is not None:
                        record(target.role, target.model, attempt, timing, "error")
                    raise
                if validate is not None:
                    try:
                        validate(content)
                    except Exception as e:  # noqa: BLE001 - any rejection means "unparseable"
                        answered = True
                        rejections.append(e)
                        raise _RetryableError(f"无法解析管线模型的响应：{self._scrub(e)}") from e
            except _RetryableError as e:
                record(target.role, target.model, attempt, timing, _result_of(e))
                timeouts_in_a_row = timeouts_in_a_row + 1 if isinstance(e, _Timeout) else 0
                if attempt == attempts:
                    where = (
                        f"，第 {forwarded_from} 次起发给 {target.model}" if forwarded_from else ""
                    )
                    raise ModelCallError(
                        f"{e}（共尝试 {attempts} 次{where}）", answered, rejections=rejections
                    ) from e
                if (
                    target is self
                    and self.fallback is not None
                    and timeouts_in_a_row >= FORWARD_AFTER_TIMEOUTS
                ):
                    target, target_body = self.fallback, self.fallback._body(messages)
                    forwarded_from = attempt + 1
                    with self._lock:
                        self.forwarded_pages.append(page)
                    logger.warning(
                        "model request timed out %d times in a row (page %s); "
                        "sending the remaining attempts to %s",
                        timeouts_in_a_row,
                        page,
                        target.model,
                    )
                wait = self._wait_before_resend(attempt, e)
                logger.warning(
                    "model request failed (attempt %d/%d): %s; retrying in %.1fs",
                    attempt,
                    attempts,
                    e,
                    wait,
                )
                with self._lock:
                    self.retry_count += 1
                time.sleep(wait)
                continue
            record(target.role, target.model, attempt, timing, "succeeded")
            if self._cache is not None:
                self._cache.put(key, content, endpoint=target.role, model=target.model)
            return content
        raise AssertionError("unreachable")

    def _hedges(self, kind: str | None) -> bool:
        """Whether this client hedges a request of ``kind`` (see the module docstring)."""
        return (
            self.hedge_after_seconds is not None
            and kind in HEDGED_KINDS
            and self.fallback is not None
            and self.fallback.endpoint is not self.endpoint
        )

    def _wait_before_resend(self, attempt: int, error: _RetryableError) -> float:
        """Seconds to wait after the failed ``attempt`` (1-based) before the next one."""
        if isinstance(error, _NetworkError):
            waits = self.settings.connection_retry_seconds
            return waits[min(attempt, len(waits)) - 1]
        return self.settings.retry_backoff_seconds * 2 ** (attempt - 1)

    def _body(self, messages: list[dict]) -> dict:
        body = {
            "model": self.settings.model,
            "messages": messages,
            "temperature": self.settings.temperature,
        }
        if self.settings.reasoning_effort is not None:
            with self._lock:
                reasoning_supported = not self._reasoning_effort_unsupported
            if reasoning_supported:
                body["reasoning_effort"] = self.settings.reasoning_effort
        if self.settings.stream:  # off: the body, and so its cache key, as before ticket 12
            body["stream"] = True
        return body

    def _send(
        self,
        body: dict,
        timing: _SendTiming,
        give_up: threading.Event | None = None,
        on_out: Callable | None = None,
    ) -> str:
        """Send ``body`` once; fill ``timing`` as it goes, also when this raises.

        ``give_up`` and ``on_out`` are for a hedged request (``_post``). The
        content it returns is the endpoint's, stripped, with any key still in
        it: the caller that started the request redacts it (``_redact``).
        """
        for stripped_retry in (False, True):
            try:
                status_code, data = self._post(body, timing, give_up, on_out)
            except _Timeout:
                self._count_timeout()
                raise
            except httpx.ConnectError as e:
                raise _NetworkError("无法连接管线模型") from e
            except httpx.TimeoutException as e:
                self._count_timeout()
                raise _Timeout(self._timeout_reason()) from e
            except httpx.TransportError as e:
                raise _NetworkError(f"与管线模型的网络连接出错：{type(e).__name__}") from e
            finally:
                if timing.started_at is not None:
                    timing.seconds = time.monotonic() - timing.sent
            if (
                not stripped_retry
                and status_code == 400
                and "reasoning_effort" in body
                and "reasoning_effort" in data.decode("utf-8", errors="replace").lower()
            ):
                with self._lock:
                    self._reasoning_effort_unsupported = True
                logger.warning(
                    "model endpoint %s rejected reasoning_effort (HTTP 400); "
                    "retrying without reasoning_effort and omitting it on subsequent requests",
                    self.settings.model,
                )
                body = {k: v for k, v in body.items() if k != "reasoning_effort"}
                continue
            break
        timing.http_status = status_code
        if status_code == 429:
            raise _HttpError("管线模型限流（HTTP 429）" + self._body_excerpt(data))
        if status_code >= 500:
            raise _HttpError(
                f"管线模型服务端出错（HTTP {status_code}）" + self._body_excerpt(data)
            )
        if status_code == 400:
            raise _HttpError("管线模型拒绝了请求（HTTP 400）" + self._body_excerpt(data))
        if status_code in (401, 403):
            raise ModelCallError(
                f"管线模型拒绝了请求（HTTP {status_code}）", category="permanent"
            )
        if status_code >= 400:
            raise ModelCallError(
                f"管线模型拒绝了请求（HTTP {status_code}）" + self._body_excerpt(data)
            )
        if self.settings.stream:
            content = self._streamed_content(data)
        else:
            try:
                content = json.loads(data)["choices"][0]["message"]["content"]
            except (ValueError, KeyError, IndexError, TypeError) as e:
                raise _RetryableError("无法解析管线模型的响应") from e
        if content is not None and not isinstance(content, str):  # e.g. an array or an object
            raise _RetryableError(f"管线模型回答的 content 不是文本（{type(content).__name__}）")
        if not content or not content.strip():
            raise _RetryableError("管线模型返回了空内容")
        return content.strip()

    def _streamed_content(self, data: bytes):
        """The answer of a streamed response: its server-sent events' content deltas, joined.

        Each event's ``data`` is a chat completion chunk, up to ``data:
        [DONE]``; comments (``:``) and other fields are skipped. Only
        ``delta.content`` of the first choice counts: thinking deltas
        (``reasoning``, ``reasoning_content``, ``reasoning_details``) are not
        read. A stream with no ``finish_reason`` broke off before the answer
        ended, and one whose ``finish_reason`` is ``error``, with an
        ``error`` chunk, or with an ``event: error`` (whatever its data
        holds, also after the answer finished) failed on the way: all are
        retried. So is a chunk whose shape is not that of a chat completion
        chunk (choices that are not a list of objects, a delta that is not an
        object, a content that is not text): it cannot be read, like an
        answer that does not parse, rather than end the request with a
        ``TypeError``.
        """
        parts: list[str] = []
        finish = None
        done = False
        unreadable = "无法解析管线模型的流式响应"
        error_in_stream = "管线模型在流式回答中出错"
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as e:
            raise _RetryableError(unreadable) from e
        for name, event in _sse_events(text):
            if name == "error":
                excerpt = self._body_excerpt(event.encode()) if event else ""
                raise _RetryableError(error_in_stream + excerpt)
            if done or event is None:
                continue
            if event == "[DONE]":
                done = True
                continue
            try:
                chunk = json.loads(event)
            except ValueError as e:
                raise _RetryableError(unreadable) from e
            if not isinstance(chunk, dict):
                raise _RetryableError(unreadable)
            if "error" in chunk:
                excerpt = self._body_excerpt(json.dumps(chunk["error"], ensure_ascii=False).encode())
                raise _RetryableError(error_in_stream + excerpt)
            choices = chunk.get("choices")
            if choices is None:
                choices = []
            if not isinstance(choices, list):
                raise _RetryableError(f"{unreadable}（choices 不是列表）")
            for choice in choices:
                if not isinstance(choice, dict):
                    raise _RetryableError(f"{unreadable}（choice 不是对象）")
                if choice.get("index", 0) != 0:
                    continue
                delta = choice.get("delta")
                if delta is None:
                    delta = {}
                if not isinstance(delta, dict):
                    raise _RetryableError(f"{unreadable}（delta 不是对象）")
                content = delta.get("content")
                if content is not None and not isinstance(content, str):
                    raise _RetryableError(
                        f"{unreadable}（content 不是文本：{type(content).__name__}）"
                    )
                if content:
                    parts.append(content)
                finish = choice.get("finish_reason") or finish
        if finish is None:
            raise _RetryableError("管线模型的流式回答在结束之前中断（没有 finish_reason）")
        if finish == "error":
            raise _RetryableError("管线模型的流式回答以出错结束（finish_reason 为 error）")
        return "".join(parts)

    def _post(
        self,
        body: dict,
        timing: _SendTiming,
        give_up: threading.Event | None = None,
        on_out: Callable | None = None,
    ) -> tuple[int, bytes]:
        """Send one chat completion; return its status code and whole body.

        With ``give_up``: raise ``_GaveUp``, sending nothing, if it is set
        before a slot is free. ``on_out(send)`` runs as the send takes its
        slot, before its thread starts (``Endpoint.start``'s ``on_created``),
        so that a cancel from then on reaches the send before it goes out.

        The endpoint gives the send a slot and sends it in its own thread,
        which sets the send's start right before the HTTP call, so that a
        send's time leaves out the wait for the slot and the thread's start.

        httpx's timeout bounds each network operation, e.g. each wait for
        the next bytes, not the whole request: a response that trickles in
        can run far longer than the timeout. So this method waits for the
        send for the request timeout and then cancels it (``_Timeout``);
        the send keeps its slot, and counts as in flight, until its
        connection has closed. ``SendCancelled`` means the client was closed.
        """
        send = self.endpoint.start(
            "/chat/completions",
            body,
            timeout=self.settings.timeout_seconds,
            on_start=self._send_started,
            on_end=self._send_ended,
            give_up=give_up,
            on_created=on_out,
        )
        if send is None:
            raise _GaveUp()
        try:
            ended = send.wait(self.settings.timeout_seconds)
            if not ended:
                send.cancel()
        finally:  # the send's thread set its start as the request went out
            timing.slot_wait_seconds = send.slot_wait_seconds
            timing.started_at, timing.sent = send.started_at, send.sent
        if not ended:
            raise _Timeout(self._timeout_reason())
        return send.result()

    def _send_started(self) -> None:
        with self._lock:
            self._in_flight += 1
            self.request_count += 1
            self.max_in_flight = max(self.max_in_flight, self._in_flight)

    def _send_ended(self) -> None:
        with self._lock:
            self._in_flight -= 1

    def _body_excerpt(self, data: bytes) -> str:
        """``：`` and the start of an error response ``data`` on one line, keys redacted; "" if empty."""
        text = self._redact(data.decode("utf-8", errors="replace"))
        text = " ".join(text.split())[:ERROR_BODY_CHARACTERS]
        return f"：{text}" if text else ""

    def _redact(self, text: str) -> str:
        """``text`` with the API key of this client and of its fallback replaced by ``REDACTED``."""
        clients = [self] if self.fallback is None else [self, self.fallback]
        keys = {client.settings.api_key for client in clients} - {""}
        for key in sorted(keys, key=len, reverse=True):  # a key inside another goes last
            text = text.replace(key, REDACTED)
        return text

    def _scrub(self, error: BaseException) -> str:
        """The text of ``error``, which the caller's ``validate`` raised, with the keys redacted.

        ``error`` is kept for the caller (``ModelCallError.rejections``; the
        caller tells its class and reads what it carries), so it is cleaned
        in place instead of being replaced: its message, its attributes
        (``_scrubbed_value``) and the exceptions it was raised from or while
        handling (their traceback frames are not touched). The cleaned
        message is returned.
        """
        shown = self._redact(str(error))
        self._scrub_exception(error, set())
        return shown

    def _scrub_exception(self, error: BaseException, seen: set[int]) -> None:
        if id(error) in seen:
            return
        seen.add(id(error))
        text = str(error)
        shown = self._redact(text)
        if shown != text:
            error.args = (shown,)
        for name, value in list(vars(error).items()):
            cleaned = self._scrubbed_value(value, seen, 0)
            if cleaned is not value:
                setattr(error, name, cleaned)
        for chained in (error.__cause__, error.__context__):
            if chained is not None:
                self._scrub_exception(chained, seen)

    def _scrubbed_value(self, value, seen: set[int], depth: int):
        """``value`` with the keys redacted in its strings, also those inside
        lists, tuples, sets, dicts and dataclass instances (copies; the
        original is not changed); any other value is returned as it is."""
        if depth > _SCRUB_DEPTH:
            return value
        if isinstance(value, str):
            return self._redact(value)
        kind = type(value)
        if kind is dict:
            return {
                self._scrubbed_value(k, seen, depth + 1): self._scrubbed_value(v, seen, depth + 1)
                for k, v in value.items()
            }
        if kind in (list, tuple, set, frozenset):
            return kind(self._scrubbed_value(v, seen, depth + 1) for v in value)
        if dataclasses.is_dataclass(value) and not isinstance(value, type):
            copied = copy.copy(value)
            for field in dataclasses.fields(value):
                cleaned = self._scrubbed_value(getattr(value, field.name), seen, depth + 1)
                object.__setattr__(copied, field.name, cleaned)
            return copied
        if isinstance(value, BaseException):
            self._scrub_exception(value, seen)
        return value

    def _count_timeout(self) -> None:
        with self._lock:
            self.timeout_count += 1

    def _timeout_reason(self) -> str:
        return f"管线模型请求超时（{self.settings.timeout_seconds:g} 秒）"

    def counters(self) -> tuple[int, int]:
        """(requests sent, timeouts) so far."""
        with self._lock:
            return self.request_count, self.timeout_count

    def close(self) -> None:
        """Cancel the endpoint's sends in flight and close it (also for a client sharing it)."""
        self.endpoint.close()


_SSE_LINE_END = re.compile(r"\r\n|\r|\n")  # not str.splitlines: a JSON string may hold U+2028


def _sse_events(text: str):
    """The name and ``data`` of each server-sent event in ``text``, its ``data:`` lines joined.

    ``data`` is None for an event without a ``data:`` line; ``name`` is ""
    for an event without an ``event:`` field.
    """
    name = ""
    lines: list[str] = []
    for line in [*_SSE_LINE_END.split(text), ""]:  # the end of the body ends an event too
        if not line:
            if name or lines:
                yield name, ("\n".join(lines) if lines else None)
                name = ""
                lines = []
            continue
        field, _, value = line.partition(":")
        if field == "event":
            name = value[1:] if value.startswith(" ") else value
        elif field == "data":
            lines.append(value[1:] if value.startswith(" ") else value)


def _result_of(error: _RetryableError) -> str:
    """The record result of a send that failed with ``error``."""
    if isinstance(error, _Timeout):
        return "timeout"
    if isinstance(error, _NetworkError):
        return "network_error"
    if isinstance(error, _HttpError):
        return "http_error"
    return "invalid_answer"


class _Candidate:
    """One send of a hedged request: its number, client, timing and end."""

    def __init__(self, number: int, client: ModelClient, body: dict, hedge: bool):
        self.number = number
        self.client = client
        self.body = body
        self.hedge = hedge  # a copy of a slow flash send
        self.timing = _SendTiming()
        self.give_up = threading.Event()  # set: a copy still waiting for a slot is not sent
        self.out_at: float | None = None  # monotonic clock as it went out
        self.copy_due = False  # its copy was due (sent or not)
        self.copy: _Candidate | None = None  # its copy, once started
        self.done = False  # its send has ended
        self.content: str | None = None  # a valid answer
        self.error: BaseException | None = None  # how it failed
        self.record_error: BaseException | None = None  # its record could not be written
        self._lock = threading.Lock()
        self._send = None
        self._cancelled = False

    def went_out(self, send) -> None:
        with self._lock:
            self._send = send
            self.out_at = time.monotonic()
            cancelled = self._cancelled
        if cancelled:
            send.cancel()

    def end(self) -> None:
        """Its send has ended: a copy still waiting for a slot is not sent."""
        with self._lock:
            self.done = True
            copy = self.copy
        if copy is not None:
            copy.give_up.set()

    def add_copy(self, copy: _Candidate) -> bool:
        """Tie ``copy`` to it; False if its send has ended already (no copy then)."""
        with self._lock:
            if self.done:
                return False
            self.copy = copy
            return True

    def cancel(self) -> None:
        """Do not send it if it is still waiting for a slot; else abort the send."""
        self.give_up.set()
        with self._lock:
            self._cancelled = True
            send = self._send
        if send is not None:
            send.cancel()


class _Hedged:
    """The coordinator of one hedged logical request (see the module docstring).

    It runs on the caller's thread; each send runs on a thread of its own
    and reports its end on ``_events``. The winner is chosen there, under
    ``_lock``, so that a send ending after it is recorded as a loser.
    """

    def __init__(self, client: ModelClient, messages, validate, page, key, record):
        self.flash = client
        self.argon = client.fallback
        self.messages = messages
        self.validate = validate
        self.page = page
        self.key = key
        self.record = record
        self.attempts = 1 + client.settings.max_retries
        self._lock = threading.Lock()
        self._events: queue.Queue = queue.Queue()
        self._winner: _Candidate | None = None
        self._sent = 0  # send numbers given out
        self._active: list[_Candidate] = []  # started and not ended (a copy: nor given up)
        self._started: list[_Candidate] = []  # every send started; guarded by ``_lock``
        self._failed: list[_Candidate] = []

    def run(self) -> str:
        target = self.flash
        last: _Candidate | None = None  # the send that failed last
        stop = False  # an error that no resend fixes
        try:
            while True:
                if not self._active:
                    if stop or self._sent == self.attempts:
                        raise self._error()
                    if last is not None:
                        self._before_resend(last)
                    self._start(target)
                kind, candidate = self._next_event()
                if kind == "hedge_due":
                    self._start(self.argon, original=candidate)
                    continue
                if kind == "gave_up":  # a copy never sent: its number is free again
                    self._active.remove(candidate)
                    self._sent -= 1
                    continue
                if kind == "out":
                    continue
                self._active.remove(candidate)
                with self._lock:
                    winner = self._winner
                if winner is not None and winner is not candidate:
                    # A loser's end that got here before the winner's: the
                    # losers are cancelled already (by the winner's thread);
                    # wait for the winner's end, i.e. its record written.
                    continue
                if candidate.record_error is not None:
                    # As without hedging: a record that cannot be written
                    # fails the request with that error.
                    raise candidate.record_error
                if winner is not None:  # the winner's end
                    self._cancel_others(winner)
                    cache = self.flash._cache
                    if cache is not None:
                        client = winner.client
                        cache.put(self.key, winner.content, endpoint=client.role, model=client.model)
                    return winner.content
                error = candidate.error
                if not isinstance(error, (_RetryableError, ModelCallError)):
                    raise error  # e.g. the client closed: unchanged, as without hedging
                self._failed.append(candidate)
                last = candidate
                if candidate.client is self.flash:
                    for other in self._active:  # a copy still waiting for a slot
                        if other.out_at is None:
                            other.give_up.set()
                if isinstance(error, ModelCallError):
                    stop = True
                elif isinstance(error, _Timeout) and candidate.client is self.flash:
                    if target is self.flash:
                        with self.flash._lock:
                            self.flash.forwarded_pages.append(self.page)
                        logger.warning(
                            "model request timed out on flash (page %s); "
                            "sending the remaining attempts to %s",
                            self.page,
                            self.argon.model,
                        )
                    target = self.argon
        finally:
            for other in list(self._active):
                other.cancel()

    def _next_event(self) -> tuple[str, _Candidate]:
        """The next send's event, or ``hedge_due`` when a flash send gets its copy now."""
        due = self._hedge_candidate()
        timeout = None
        if due is not None:
            timeout = max(0.0, due.out_at + self.flash.hedge_after_seconds - time.monotonic())
        try:
            return self._events.get(timeout=timeout)
        except queue.Empty:
            due.copy_due = True
            return "hedge_due", due

    def _hedge_candidate(self) -> _Candidate | None:
        """The flash send that is to get a copy once it is old enough, if any."""
        if len(self._active) != 1 or self._sent >= self.attempts:
            return None
        [candidate] = self._active
        if candidate.client is not self.flash or candidate.copy_due or candidate.out_at is None:
            return None
        with self._lock:
            return None if self._winner is not None else candidate

    def _start(self, client: ModelClient, original: _Candidate | None = None) -> None:
        """Start a send to ``client``: a copy of ``original``, or else the next send."""
        hedge = original is not None
        candidate = _Candidate(self._sent + 1, client, client._body(self.messages), hedge)
        if hedge and not original.add_copy(candidate):
            return  # the original has just ended: its end is on its way
        self._sent += 1
        self._active.append(candidate)
        with self._lock:
            self._started.append(candidate)
        if hedge:
            logger.warning(
                "model request has run %gs on flash with no answer (page %s); "
                "sending a copy to %s",
                self.flash.hedge_after_seconds,
                self.page,
                client.model,
            )
        elif candidate.number > 1:
            with self.flash._lock:
                self.flash.retry_count += 1
        # Not a daemon: a loser ends, and writes its record, after the request
        # has returned; the process's exit joins it (``process_exit``). It
        # ends soon: a loser is cancelled, and closing the client cancels all.
        threading.Thread(target=self._run_send, args=(candidate,), name="model-hedge", daemon=False).start()

    def _run_send(self, candidate: _Candidate) -> None:
        client, timing = candidate.client, candidate.timing
        out_reported = False

        def out(send) -> None:
            nonlocal out_reported
            candidate.went_out(send)
            if not out_reported:
                out_reported = True
                if candidate.hedge:
                    with self.flash._lock:
                        self.flash.hedge_count += 1
                self._events.put(("out", candidate))

        result = None
        try:
            # Redacted as it arrives, with the keys of both endpoints: ``flash``
            # started the request and knows its fallback, whichever send this is.
            content = self.flash._redact(
                client._send(candidate.body, timing, candidate.give_up if candidate.hedge else None, out)
            )
            if self.validate is not None:
                try:
                    self.validate(content)
                except Exception as e:  # noqa: BLE001 - any rejection means "unparseable"
                    raise _Rejected(f"无法解析管线模型的响应：{self.flash._scrub(e)}", e) from e
            candidate.content = content
        except _GaveUp:
            self._events.put(("gave_up", candidate))
            return
        except ModelCallError as e:
            candidate.error, result = e, "http_error"
        except _RetryableError as e:
            candidate.error, result = e, _result_of(e)
        except BaseException as e:  # noqa: BLE001 - the coordinator raises it
            candidate.error, result = e, "error"
        candidate.end()
        with self._lock:
            if self._winner is not None:
                result = "cancelled_for_winner"
            elif candidate.error is None:
                self._winner, result = candidate, "succeeded"
            others = [c for c in self._started if c is not candidate]
        if result == "succeeded":
            for other in others:  # at once, before anything else (spec section 8)
                other.cancel()
        try:
            if timing.started_at is not None:
                self.record(client.role, client.model, candidate.number, timing, result, candidate.hedge)
        except BaseException as e:  # noqa: BLE001 - the coordinator raises it
            candidate.record_error = e
            if result == "cancelled_for_winner":
                # Nobody waits for a loser's end: say it here.
                logger.warning(
                    "the record of a losing model request send could not be written: %s", e
                )
        finally:  # every send that went for a slot ends exactly once
            self._events.put(("ended", candidate))

    def _cancel_others(self, winner: _Candidate) -> None:
        for other in list(self._active):
            if other is not winner:
                other.cancel()

    def _before_resend(self, last: _Candidate) -> None:
        error = last.error
        wait = self.flash._wait_before_resend(self._sent, error)
        logger.warning(
            "model request failed (attempt %d/%d): %s; retrying in %.1fs",
            self._sent,
            self.attempts,
            error,
            wait,
        )
        time.sleep(wait)

    def _error(self) -> ModelCallError:
        """The request's error once every send has failed (see the module docstring)."""
        failed = sorted(self._failed, key=lambda c: c.number)
        rejections = [c.error.rejection for c in failed if isinstance(c.error, _Rejected)]
        credential = [
            c for c in failed if isinstance(c.error, ModelCallError) and c.error.category == "permanent"
        ]
        last = (credential or failed)[-1]
        if isinstance(last.error, ModelCallError):
            # As without hedging: an HTTP error no resend fixes is the
            # request's error as it is (``answered`` false), not a rejection.
            error = last.error
            error.rejections = rejections
            return error
        on_argon = sum(1 for c in failed if c.client is self.argon)
        where = f"，其中 {on_argon} 次发给 {self.argon.model}" if on_argon else ""
        error = ModelCallError(
            f"{last.error}（共尝试 {len(failed)} 次{where}）", bool(rejections), rejections=rejections
        )
        error.__cause__ = last.error
        return error


# The connection test of a model profile (M4 ticket 02, ADR 0005).
CONNECTION_TEST_MESSAGES = [
    {
        "role": "system",
        "content": "This is a connection test of the translation pipeline. "
        'Reply with exactly this JSON object and nothing else: {"ok": true}',
    },
    {"role": "user", "content": 'Return {"ok": true}.'},
]
CONNECTION_TEST_TIMEOUT_SECONDS = 60.0  # at most; a profile's shorter request timeout wins
# The outcomes of a connection test; "http_error" is any other HTTP error (429, 5xx).
CONNECTION_TEST_RESULTS = (
    "succeeded",
    "invalid_address",
    "unreachable",
    "unauthorized",
    "model_not_found",
    "timeout",
    "unparseable",
    "http_error",
)
_CONNECTION_TEST_MESSAGES = {
    "succeeded": "连接成功",
    "invalid_address": "地址无效",
    "unreachable": "地址连不上",
    "unauthorized": "密钥无效",
    "model_not_found": "模型不存在",
    "timeout": "请求超时",
    "unparseable": "回答不能解析",
    "http_error": "端点出错",
}


@dataclass(frozen=True)
class ConnectionCheck:
    """The outcome of ``check_connection``: one of ``CONNECTION_TEST_RESULTS``."""

    result: str
    message: str  # readable Chinese, with the endpoint's reason; never the API key
    seconds: float
    http_status: int | None = None

    @property
    def ok(self) -> bool:
        return self.result == "succeeded"


def check_connection(settings: ModelSettings) -> ConnectionCheck:
    """Send one small request with the paper task's parameters; tell the outcome.

    The body is built as for every paper task request (model, reasoning
    effort, temperature, streaming: ``ModelClient._body``), and the answer's message
    ``content`` must be the JSON object ``{"ok": true}``, fenced or not;
    a model's thinking (DeepSeek's ``reasoning_content`` or ``reasoning``)
    is not read. One send: no retry, no cache, a timeout of at most
    ``CONNECTION_TEST_TIMEOUT_SECONDS``. A 404, or a 400 or 422 whose body
    names the model, means the model does not exist. An address that cannot
    be one (``settings.base_url_problem``), or an error building the client,
    is ``invalid_address``; a content that is not a string, ``unparseable``.
    The message never holds the API key: where the endpoint's text or an
    exception's echoes it, it reads ``REDACTED``.
    """
    settings = replace(
        settings,
        timeout_seconds=min(settings.timeout_seconds, CONNECTION_TEST_TIMEOUT_SECONDS),
        max_retries=0,
        concurrency=1,
        cache_dir=None,
    )
    timing = _SendTiming()
    started = time.monotonic()

    def outcome(result: str, detail: str = "") -> ConnectionCheck:
        # The detail is the endpoint's text (an answer's start, an error
        # body, an exception): an echoed key, bare or after "Bearer ", goes.
        if settings.api_key:
            detail = detail.replace(settings.api_key, REDACTED)
        message = _CONNECTION_TEST_MESSAGES[result] + (f"：{detail}" if detail else "")
        return ConnectionCheck(result, message, round(time.monotonic() - started, 3), timing.http_status)

    problem = base_url_problem(settings.base_url)
    if problem:
        return outcome("invalid_address", problem)
    try:
        client = ModelClient(settings)
    except Exception as e:  # noqa: BLE001 - its text goes through the redaction too
        return outcome("invalid_address", f"{type(e).__name__}: {e}")
    try:
        try:
            content = client._send(client._body(CONNECTION_TEST_MESSAGES), timing)
        except httpx.InvalidURL as e:
            return outcome("invalid_address", f"{type(e).__name__}: {e}")
        except _Timeout as e:
            return outcome("timeout", str(e))
        except _NetworkError as e:
            cause = f"{type(e.__cause__).__name__}" if e.__cause__ else ""
            return outcome("unreachable", f"{e}（{cause}）" if cause else str(e))
        except (ModelCallError, _HttpError) as e:
            status = timing.http_status
            if status in (401, 403):
                return outcome("unauthorized", str(e))
            if status == 404 or (status in (400, 422) and "model" in str(e).lower()):
                return outcome("model_not_found", str(e))
            return outcome("http_error", str(e))
        except _RetryableError as e:  # an empty or malformed response body
            return outcome("unparseable", str(e))
        try:
            answer = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", content))
        except ValueError:
            answer = None
        if not isinstance(answer, dict) or answer.get("ok") is not True:
            # Redacted before it is cut, so no part of an echoed key is left.
            shown = content.replace(settings.api_key, REDACTED) if settings.api_key else content
            return outcome("unparseable", f"回答不是 {{\"ok\": true}}：{' '.join(shown.split())[:80]}")
        return outcome("succeeded")
    finally:
        client.close()


class PipelineModels:
    """The paper task's two clients (ADR 0004).

    ``argon`` takes the paper dossier, the term list and the promoted glosses
    request; ``flash`` takes everything else and forwards to ``argon``. Both
    write their request records to ``request_log``.

    When both have the same address and API key they share one endpoint,
    with one budget of flash's concurrency setting (spec section 7).
    """

    def __init__(self, settings: PipelineSettings, request_log: RequestLog | None = None):
        self.request_log = request_log
        self.profile = settings.profile  # {"id", "name"} of a service task; None for ``run``
        flash, argon = settings.flash, settings.argon
        flash_endpoint = Endpoint(flash)
        argon_endpoint = None
        # Argon's own setting when it is ignored (shared budget), else None.
        self.ignored_argon_concurrency: int | None = None
        if _endpoint_identity(flash) == _endpoint_identity(argon):
            argon_endpoint = flash_endpoint
            self.ignored_argon_concurrency = argon.concurrency
            logger.info(
                "flash and argon have the same address and API key: they share one budget "
                "of %d requests in flight (flash's setting); argon's concurrency setting "
                "(%d) is ignored",
                flash.concurrency,
                argon.concurrency,
            )
        self.argon = ModelClient(argon, role="argon", request_log=request_log, endpoint=argon_endpoint)
        # Hedging needs two endpoints: none in a single-model configuration.
        hedge_after = None if argon_endpoint is not None else settings.hedge_after_seconds
        self.flash = ModelClient(
            flash,
            fallback=self.argon,
            role="flash",
            request_log=request_log,
            endpoint=flash_endpoint,
            hedge_after_seconds=hedge_after,
        )

    @property
    def shared_budget(self) -> bool:
        return self.flash.endpoint is self.argon.endpoint

    def endpoints(self) -> dict[str, ModelClient]:
        return {"flash": self.flash, "argon": self.argon}

    def usage(self) -> dict[str, dict[str, int]]:
        """Requests sent and timeouts so far, by model name."""
        usage: dict[str, dict[str, int]] = {}
        for client in self.endpoints().values():
            requests, timeouts = client.counters()
            counts = usage.setdefault(client.model, {"requests": 0, "timeouts": 0})
            counts["requests"] += requests
            counts["timeouts"] += timeouts
        return usage

    def close(self) -> None:
        for client in self.endpoints().values():
            client.close()


_DEFAULT_PORTS = {"http": 80, "https": 443}


def _endpoint_identity(settings: ModelSettings) -> tuple:
    """What makes two settings one endpoint: the address and the API key.

    Only the case of the scheme and host, a default port and a single
    trailing slash are set aside; the rest (path, query) is compared as
    written, without decoding, so ``/a%2Fb`` and ``/a/b`` stay apart.
    """
    url = urlsplit(settings.base_url)
    scheme = url.scheme.lower()
    path = url.path[:-1] if url.path.endswith("/") else url.path
    port = url.port or _DEFAULT_PORTS.get(scheme)
    return (scheme, url.username, url.password, url.hostname, port, path, url.query, settings.api_key)


class ResponseCache:
    """Successful answers on disk, one JSON file per request-body hash."""

    def __init__(self, directory: Path):
        self.directory = Path(directory)

    @staticmethod
    def key(body: dict) -> str:
        data = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(data.encode("utf-8")).hexdigest()

    def get(self, key: str) -> str | None:
        entry = self.entry(key)
        return entry["content"] if entry is not None else None

    def entry(self, key: str) -> dict | None:
        """``{"content", "endpoint", "model"}``; entries from before ticket 12 hold only content."""
        try:
            entry = json.loads(self._path(key).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(entry, dict) or not isinstance(entry.get("content"), str):
            return None
        return entry

    def put(
        self, key: str, content: str, endpoint: str | None = None, model: str | None = None
    ) -> None:
        """Save an answer with the endpoint role and model that gave it."""
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".tmp{os.getpid()}-{threading.get_ident()}")
        entry = {"content": content, "endpoint": endpoint, "model": model}
        tmp.write_text(json.dumps(entry, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)

    def _path(self, key: str) -> Path:
        return self.directory / key[:2] / f"{key}.json"
