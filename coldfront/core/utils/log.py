# SPDX-FileCopyrightText: (C) ColdFront Authors
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""A rate-limited, sanitized replacement for Django's admin email handler."""

import logging
import socket
from time import monotonic

from django.utils.log import AdminEmailHandler

from coldfront.core.utils.common import import_from_settings
from coldfront.core.utils.mail import send_email

EMAIL_ENABLED = import_from_settings("EMAIL_ENABLED", False)
if EMAIL_ENABLED:
    EMAIL_SENDER = import_from_settings("EMAIL_SENDER")
    EMAIL_ADMIN_LIST = import_from_settings("EMAIL_ADMIN_LIST")

ERROR_EMAIL_SOURCE_NAME = import_from_settings("ERROR_EMAIL_SOURCE_NAME", "")
ERROR_EMAIL_SUPPRESSION_WINDOW = import_from_settings("ERROR_EMAIL_SUPPRESSION_WINDOW", 300)

_ERROR_STATE_TTL = max(ERROR_EMAIL_SUPPRESSION_WINDOW * 6, 3600)
_IGNORED_ERROR_FRAGMENTS = ("Service Unavailable", "Invalid HTTP_HOST header")
_GENERIC_BODY = "An error has occurred on RT Projects. Please check the log file for more details."
_DATABASE_BODY = "A database access error has occurred on RT Projects. Please check the log file for more details."


class CustomAdminEmailHandler(AdminEmailHandler):
    """Emails a sanitized, de-duplicated notice when an error is logged.

    The email body is deliberately generic: tracebacks can contain settings,
    SQL, or request data that must not leave the server. The subject carries
    the exception class name so admins can triage without opening the logs.

    Reports of the same error (same exception type and message) within
    ERROR_EMAIL_SUPPRESSION_WINDOW seconds are dropped so an outage cannot
    flood inboxes; the next notice for that error reports how many occurrences
    were suppressed. The tally is per logging process (each gunicorn worker
    owns one handler), which keeps suppression working even when the cache
    backend is down.
    """

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._notices = {}

    def emit(self, record: logging.LogRecord) -> None:
        """Deduplicate and classify the record, then email a sanitized notice.

        Every failure is routed to logging's handleError so a broken mail
        backend never surfaces inside the code that logged the error.
        """
        if not EMAIL_ENABLED:
            return
        try:
            self._emit(record)
        except Exception:
            self.handleError(record)

    def _emit(self, record: logging.LogRecord) -> None:
        now = monotonic()
        self._forget_stale(now)
        if self._is_ignored(record):
            return
        fingerprint = self._fingerprint(record)
        last_sent, suppressed = self._notices.get(fingerprint, (float("-inf"), 0))
        if now - last_sent < ERROR_EMAIL_SUPPRESSION_WINDOW:
            self._notices[fingerprint] = (last_sent, suppressed + 1)
            return
        self._notices[fingerprint] = (now, 0)
        send_email(self._subject(record), self._body(record, suppressed), EMAIL_SENDER, EMAIL_ADMIN_LIST)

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

    def _subject(self, record: logging.LogRecord) -> str:
        """Return the email subject, naming the exception class when present."""
        if record.exc_info and record.exc_info[0] is not None:
            return f"An error occurred on RT Projects: {record.exc_info[0].__name__}"
        return "An error occurred on RT Projects"

    def _body(self, record: logging.LogRecord, suppressed: int) -> str:
        """Return the sanitized body: generic text, source label, repeat counts."""
        body = _GENERIC_BODY
        if "1045" in self._error_text(record):
            body = _DATABASE_BODY
        body = f"{body} The error was logged on {self._source_label(record)}."
        if suppressed:
            body = f"{body} This error occurred {suppressed} more times since the previous notice."
        return body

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
