# SPDX-FileCopyrightText: (C) ColdFront Authors
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A rate-limited, sanitized replacement for Django's admin email handler.

Errors are batched into digest emails, de-duplicated across workers by a
suppression window backed by the shared cache, and scrubbed of message and
traceback content.
"""

import hashlib
import logging
import re
import socket
import threading
from collections import namedtuple
from threading import Timer
from time import monotonic

from django.core.cache import cache
from django.db.utils import InterfaceError, OperationalError
from django.utils.log import AdminEmailHandler

from coldfront.core.utils import mail
from coldfront.core.utils.common import import_from_settings
from coldfront.core.utils.mail import send_email

EMAIL_ENABLED = import_from_settings("EMAIL_ENABLED", False)
if EMAIL_ENABLED:
    EMAIL_SENDER = import_from_settings("EMAIL_SENDER")
    EMAIL_ADMIN_LIST = import_from_settings("EMAIL_ADMIN_LIST")

ERROR_EMAIL_SOURCE_NAME = import_from_settings("ERROR_EMAIL_SOURCE_NAME", "")
ERROR_EMAIL_SUPPRESSION_WINDOW = import_from_settings("ERROR_EMAIL_SUPPRESSION_WINDOW", 300)
ERROR_EMAIL_BATCH_WINDOW = import_from_settings("ERROR_EMAIL_BATCH_WINDOW", 300)

_ERROR_STATE_TTL = max(ERROR_EMAIL_SUPPRESSION_WINDOW * 6, 3600)
# A lost claim's tally must outlive the claim so the next winner can report it.
_TALLY_CACHE_TTL = ERROR_EMAIL_SUPPRESSION_WINDOW * 2
_IGNORED_ERROR_FRAGMENTS = ("Service Unavailable", "Invalid HTTP_HOST header")
_GENERIC_BODY = "An error has occurred on RT Projects. Please check the log file for more details."
_DATABASE_BODY = "A database access error has occurred on RT Projects. Please check the log file for more details."
_DATABASE_ERROR_TYPES = (OperationalError, InterfaceError)
_DATABASE_ERROR_CODES = re.compile(r"\b(?:1040|1044|1045|2002|2003|2006|2013)\b")
_UNCLASSIFIED_LABEL = "General error"
# Digests list at most this many error types before summarizing the rest.
_DIGEST_GROUP_CAP = 10
# Subjects and per-item lines (labels, origins, sources) show at most this
# many entries before adding "and N more".
_SUMMARY_ITEM_CAP = 3
_MAX_PATH_LENGTH = 200
_MAIL_LOGGER_NAME = mail.__name__


class IgnoreMailLoggerFilter(logging.Filter):
    """Drops records from the mail helper before they become email notices.

    The handler is typically attached to the root logger, so delivery
    failures logged by the mail module itself would otherwise be batched and
    emailed: a failed email would trigger another email, retrying forever.
    The console handler still records these errors in the log file.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        """Return True for records that did not come from the mail module."""
        name = record.name
        return name != _MAIL_LOGGER_NAME and not name.startswith(f"{_MAIL_LOGGER_NAME}.")


# One batched error awaiting the next flush.
_PendingNotice = namedtuple(
    "_PendingNotice",
    (
        "count",  # number of occurrences seen this window
        "suppressed",  # tally dropped by the suppression window since the previous notice
        "label",  # the exception class name (None for message-only records)
        "is_database",  # flagged as a connection-level database error
        "source",  # names the host
        "origin",  # names the logger and request path
        "had_previous",  # an earlier notice for this error exists; drives the "since the previous notice" wording
    ),
)


class CustomAdminEmailHandler(AdminEmailHandler):
    """Emails sanitized digests of logged errors instead of one email each.

    The email body is deliberately generic: tracebacks can contain settings,
    SQL, or request data that must not leave the server. The subject carries
    the exception class name(s) so admins can triage without opening the logs.
    Each notice does name its origin: the logger that recorded the error and,
    for request-scoped errors, the request method and URL path (never the
    query string, the message, or the traceback).

    Notices are batched: errors logged within ERROR_EMAIL_BATCH_WINDOW seconds
    of each other are grouped into a single email flushed by a timer thread, so
    a sustained outage produces at most one email per window per logging
    process (each gunicorn worker owns one handler) instead of one per
    occurrence. The digest lists each exception type with its occurrence count;
    a batch containing a single error keeps the classic notice format.
    Connection-level database errors (an outage, bad credentials, a saturated
    server) are flagged in the body by exception type or MySQL error code.

    On top of the batching, reports of the same error (same exception type and
    message) within ERROR_EMAIL_SUPPRESSION_WINDOW seconds are dropped; the
    next notice for that error reports how many occurrences were suppressed.
    Suppression is coordinated across workers through Django's shared cache:
    the first worker to flush an error claims it for the window (an atomic
    cache add) and emails the notice, while the losers fold their occurrences
    into a shared tally that the next claim reports. Cache calls run only on
    the flush thread, never under the handler lock, so a slow cache cannot
    stall request threads. If the cache is unreachable, suppression falls
    back to the per-process state, so notices keep going out (duplicated
    across workers) rather than stopping; a process-local cache backend (e.g.
    LocMemCache) behaves the same way. If sending a digest fails, the batch
    is kept, its claim released, and the send retried on the next window.
    Delivery failures logged by the mail module itself are never emailed (see
    IgnoreMailLoggerFilter), so a broken mail backend cannot report on
    itself.
    """

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.addFilter(IgnoreMailLoggerFilter())
        self._lock = threading.Lock()
        self._pending = {}
        self._notices = {}
        self._flush_timer = None

    def emit(self, record: logging.LogRecord) -> None:
        """Batch the record for the next digest without ever raising.

        Any failure while batching is routed to logging's handleError so it
        never surfaces inside the code that logged the error. Mail delivery
        happens later, on the flush timer.
        """
        if not EMAIL_ENABLED:
            return
        try:
            self._emit(record)
        except Exception:
            self.handleError(record)

    def _emit(self, record: logging.LogRecord) -> None:
        """Batch the record for the next flush and arm the flush timer.

        Suppression is decided when the batch is flushed, so it can be
        coordinated through the shared cache across workers.
        """
        if self._is_ignored(record):
            return
        fingerprint = self._fingerprint(record)
        label = None
        if record.exc_info and record.exc_info[0] is not None:
            label = record.exc_info[0].__name__
        is_database = self._is_database(record)
        source = self._source_label(record)
        origin = self._origin_label(record)
        with self._lock:
            notice = self._pending.get(fingerprint)
            if notice is None:
                self._pending[fingerprint] = _PendingNotice(
                    count=1,
                    suppressed=0,
                    label=label,
                    is_database=is_database,
                    source=source,
                    origin=origin,
                    had_previous=False,
                )
            else:
                self._pending[fingerprint] = notice._replace(count=notice.count + 1)
            self._schedule_flush_locked()

    def _flush(self) -> None:
        """Send one digest for the batch and reset the batching state.

        Each fingerprint is first claimed in the shared cache: the first
        worker to flush an error wins and emails the notice, while the losers
        fold their occurrences into a shared tally for the next winner to
        report. If the cache is unreachable, suppression falls back to the
        per-process state so notices keep going out. On a send failure the
        winners are re-queued and their claims released for the next window.
        """
        # One timestamp serves the stale sweep, the fallback window check, and
        # the success stamp.
        now = monotonic()
        with self._lock:
            self._forget_stale(now)
            pending = self._pending
            self._pending = {}
            self._flush_timer = None
            local_tallies = {}
            for fingerprint in pending:
                if fingerprint in self._notices:
                    last_sent, tally = self._notices[fingerprint]
                    local_tallies[fingerprint] = tally
                    # Hand the local tally to the claim below so it is
                    # reported (or restored by the fallback) exactly once.
                    self._notices[fingerprint] = (last_sent, 0)
                else:
                    local_tallies[fingerprint] = 0
            noticed = set(self._notices)
        try:
            winners = self._claim_winners(pending, local_tallies, noticed)
        except Exception:
            # The shared cache is unreachable; fall back to the per-process
            # suppression state so notices keep going out, duplicated across
            # workers for as long as the cache stays down.
            with self._lock:
                winners = self._suppress_locally_locked(pending, now, local_tallies)
        if not winners:
            return
        try:
            self._send_digest(winners)
        except Exception:
            # Keep the batch and try again on the next window so a broken mail
            # backend cannot silently discard reports or kill the timer thread.
            # Release the claims so the retry is not suppressed by them; if
            # the cache is down too, they lapse with the suppression window.
            for fingerprint in winners:
                try:
                    cache.delete(self._cache_key(fingerprint, "claim"))
                except Exception:
                    break
            with self._lock:
                self._requeue_locked(winners)
            return
        with self._lock:
            for fingerprint in winners:
                self._notices[fingerprint] = (now, 0)

    def _claim_winners(self, pending: dict, local_tallies: dict, noticed: set) -> dict:
        """Return the batched notices that won the right to email, tallies merged.

        Each fingerprint is claimed in the shared cache for the suppression
        window; losing fingerprints fold their occurrences into the shared
        tally for the next winner to report. Raises when the cache is
        unreachable; claims made before the failure stay held and lapse with
        their window.
        """
        winners = {}
        for fingerprint, notice in pending.items():
            # A re-queued notice's suppressed tally was consumed from the
            # cache by its failed send; fold it back so a lost claim cannot
            # drop it.
            won, prior = self._claim(fingerprint, notice.count + notice.suppressed + local_tallies[fingerprint])
            if not won:
                continue
            suppressed = notice.suppressed + prior + local_tallies[fingerprint]
            winners[fingerprint] = notice._replace(
                suppressed=suppressed,
                had_previous=notice.had_previous or bool(suppressed) or fingerprint in noticed,
            )
        return winners

    def _claim(self, fingerprint: str, count: int) -> tuple:
        """Claim the right to email a fingerprint, coordinated via the cache.

        Returns (won, prior): won is True when the suppression-window claim
        was acquired, prior is the tally of occurrences other workers
        suppressed since the previous notice (always 0 when the claim is
        lost). Losing calls fold count into that tally so those occurrences
        reach a future notice. Boundary races can under-report the tally
        slightly, but the atomic add means two workers can never both email
        the same error. Raises when the cache is unreachable.
        """
        tally_key = self._cache_key(fingerprint, "tally")
        prior = cache.get(tally_key) or 0
        if cache.add(self._cache_key(fingerprint, "claim"), 1, ERROR_EMAIL_SUPPRESSION_WINDOW):
            cache.delete(tally_key)
            return True, prior
        try:
            cache.incr(tally_key, count)
        except ValueError:
            # The tally expired between the get and the incr; start a new one.
            cache.set(tally_key, count, _TALLY_CACHE_TTL)
        return False, 0

    @staticmethod
    def _cache_key(fingerprint: str, kind: str) -> str:
        """Return the shared-cache key for a fingerprint: "claim" or "tally".

        The fingerprint is hashed so unbounded or adversarial error messages
        cannot produce unbounded cache keys.
        """
        digest = hashlib.sha256(fingerprint.encode()).hexdigest()
        return f"coldfront:error-email:{kind}:{digest}"

    def _suppress_locally_locked(self, pending: dict, now: float, local_tallies: dict) -> dict:
        """Fall back to per-process suppression when the cache is unreachable.

        Callers must hold the handler lock. Returns the notices that may be
        emailed now; occurrences inside their suppression window are folded
        back into the local tallies for the next notice to report.
        """
        winners = {}
        for fingerprint, notice in pending.items():
            last_sent, tally = self._notices.get(fingerprint, (float("-inf"), 0))
            if now - last_sent < ERROR_EMAIL_SUPPRESSION_WINDOW:
                # Keep every dropped occurrence reportable, including the
                # notice's own suppressed tally (it may come from a failed
                # send that never delivered).
                self._notices[fingerprint] = (
                    last_sent,
                    tally + notice.suppressed + local_tallies.get(fingerprint, 0) + notice.count,
                )
                continue
            suppressed = notice.suppressed + tally + local_tallies.get(fingerprint, 0)
            winners[fingerprint] = notice._replace(
                suppressed=suppressed,
                had_previous=notice.had_previous or bool(suppressed) or fingerprint in self._notices,
            )
            self._notices[fingerprint] = (now, 0)
        return winners

    def _send_digest(self, batch: dict) -> None:
        """Email the batch: the single-error format for one, a digest for more."""
        if len(batch) == 1:
            self._send_single(next(iter(batch.values())))
        else:
            self._send_summary(batch)

    def _send_single(self, notice: _PendingNotice) -> None:
        """Email a batch of one error in the classic single-error format."""
        subject = "An error occurred on RT Projects"
        if notice.label:
            subject = f"{subject}: {notice.label}"
        body = _DATABASE_BODY if notice.is_database else _GENERIC_BODY
        body = f"{body} The error was logged on {notice.source} by {notice.origin}."
        occurrences = notice.count + notice.suppressed
        if notice.had_previous or notice.count > 1:
            unit = "time" if occurrences == 1 else "times"
            if notice.had_previous:
                body = f"{body} This error occurred {occurrences} {unit} since the previous notice."
            else:
                body = f"{body} This error occurred {occurrences} {unit}."
        send_email(subject, body, EMAIL_SENDER, EMAIL_ADMIN_LIST)

    def _send_summary(self, batch: dict) -> None:
        """Email a digest listing every batched error type with its count."""
        notices = list(batch.values())
        ranked = self._rank(notices, "label")
        total = sum(notice.count for notice in notices)
        names = ", ".join(label for label, _ in ranked[:_SUMMARY_ITEM_CAP])
        suffix = f" ({names})"
        if len(ranked) > _SUMMARY_ITEM_CAP:
            suffix = f"{suffix} and {len(ranked) - _SUMMARY_ITEM_CAP} more error types"
        send_email(
            f"{total} errors occurred on RT Projects{suffix}",
            self._summary_body(notices, ranked),
            EMAIL_SENDER,
            EMAIL_ADMIN_LIST,
        )

    def _summary_body(self, notices: list, ranked: list) -> str:
        """Return the digest body: hosts, per-type counts, and flags."""
        sources = []
        for notice in notices:
            if notice.source not in sources:
                sources.append(notice.source)
        shown_sources = ", ".join(sources[:_SUMMARY_ITEM_CAP])
        if len(sources) > _SUMMARY_ITEM_CAP:
            shown_sources = f"{shown_sources} and {len(sources) - _SUMMARY_ITEM_CAP} more"
        body = f"{_GENERIC_BODY} The errors were logged on {shown_sources}. The following errors were recorded:"
        for label, count in ranked[:_DIGEST_GROUP_CAP]:
            unit = "occurrence" if count == 1 else "occurrences"
            body = f"{body}\n- {label}: {count} {unit}"
        if len(ranked) > _DIGEST_GROUP_CAP:
            body = f"{body}\n- and {len(ranked) - _DIGEST_GROUP_CAP} more error types"
        origins = self._rank(notices, "origin")
        shown_origins = ", ".join(f"{origin} ({count})" for origin, count in origins[:_SUMMARY_ITEM_CAP])
        if len(origins) > _SUMMARY_ITEM_CAP:
            shown_origins = f"{shown_origins}, and {len(origins) - _SUMMARY_ITEM_CAP} more"
        body = f"{body}\nLogged from {shown_origins}."
        suppressed = sum(notice.suppressed for notice in notices)
        if suppressed:
            tally = "occurrence was" if suppressed == 1 else "occurrences were"
            body = f"{body}\nAn additional {suppressed} {tally} suppressed since the previous notices."
        if any(notice.is_database for notice in notices):
            body = f"{body}\n{_DATABASE_BODY}"
        return body

    @staticmethod
    def _rank(notices: list, attribute: str) -> list:
        """Return (value, occurrence count) pairs sorted by count, then name.

        Blank values are reported under the unclassified label.
        """
        counts = {}
        for notice in notices:
            value = getattr(notice, attribute) or _UNCLASSIFIED_LABEL
            counts[value] = counts.get(value, 0) + notice.count
        return sorted(counts.items(), key=lambda item: (-item[1], item[0]))

    def _requeue_locked(self, pending: dict) -> None:
        """Return an unsent batch to the queue, merged with any new notices.

        The suppressed tally and previous-notice flag survive the merge so
        the retry still reports them.
        """
        for fingerprint, notice in pending.items():
            existing = self._pending.get(fingerprint)
            if existing is None:
                self._pending[fingerprint] = notice
            else:
                self._pending[fingerprint] = existing._replace(
                    count=existing.count + notice.count,
                    # Concurrent failed sends carry disjoint tallies; add them.
                    suppressed=existing.suppressed + notice.suppressed,
                    had_previous=existing.had_previous or notice.had_previous,
                )
        self._schedule_flush_locked()

    def _schedule_flush_locked(self) -> None:
        """Arm the one flush timer. Callers must hold the handler lock."""
        if self._flush_timer is not None:
            return
        timer = Timer(ERROR_EMAIL_BATCH_WINDOW, self._flush)
        timer.daemon = True
        try:
            timer.start()
        except Exception:
            # Leave the slot free so a later emit can schedule the flush again.
            return
        self._flush_timer = timer

    def _fingerprint(self, record: logging.LogRecord) -> str:
        """Return the identity used to group duplicate reports."""
        if record.exc_info and record.exc_info[0] is not None:
            return f"{record.exc_info[0].__name__}: {record.exc_info[1]}"
        return record.getMessage()

    def _error_text(self, record: logging.LogRecord) -> str:
        """Return the record's message plus its exception text, if any."""
        text = record.getMessage()
        if record.exc_info and record.exc_info[1] is not None:
            text = f"{text}\n{record.exc_info[1]}"
        return text

    def _is_ignored(self, record: logging.LogRecord) -> bool:
        """Return True for known non-actionable errors that must not email."""
        return any(fragment in self._error_text(record) for fragment in _IGNORED_ERROR_FRAGMENTS)

    def _origin_label(self, record: logging.LogRecord) -> str:
        """Return the sanitized origin of the record: logger and request path.

        The logger names the module that reported the error (e.g. a view
        module or the Django-Q worker). The request's method and path locate
        the URL that triggered it; the query string is dropped because that is
        where user-supplied input lives, and the path is capped in case of
        pathological requests. No database lookups happen here on purpose:
        during a database outage this code must not touch the database.
        """
        origin = record.name
        try:
            request = record.request
            origin = f"{origin} ({request.method} {request.path[:_MAX_PATH_LENGTH]})"
        except Exception:
            pass
        return origin

    def _is_database(self, record: logging.LogRecord) -> bool:
        """Return True for connection-level database errors, e.g. an outage."""
        if record.exc_info and record.exc_info[1] is not None:
            if isinstance(record.exc_info[1], _DATABASE_ERROR_TYPES):
                return True
        return bool(_DATABASE_ERROR_CODES.search(self._error_text(record)))

    def _source_label(self, record: logging.LogRecord) -> str:
        """Return the most meaningful name for where the error was logged.

        A configured ERROR_EMAIL_SOURCE_NAME wins; otherwise the request's
        Host header names the site for request-scoped errors, and the machine
        hostname is the last resort (a container id under Docker).
        """
        if ERROR_EMAIL_SOURCE_NAME:
            return ERROR_EMAIL_SOURCE_NAME
        try:
            return record.request.get_host()
        except Exception:
            return socket.gethostname()

    def _forget_stale(self, now: float) -> None:
        """Forget tallies for errors that have not recurred recently."""
        stale = [key for key, (last_sent, _) in self._notices.items() if now - last_sent > _ERROR_STATE_TTL]
        for key in stale:
            del self._notices[key]
