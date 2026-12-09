# SPDX-FileCopyrightText: (C) ColdFront Authors
#
# SPDX-License-Identifier: AGPL-3.0-or-later

import logging
from unittest import mock

from django.test import SimpleTestCase

from coldfront.core.utils import log


def make_record(message="Internal Server Error: /path/", exc_info=None, request=None):
    record = logging.LogRecord(
        name="django.request",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg=message,
        args=(),
        exc_info=exc_info,
    )
    if request is not None:
        record.request = request
    return record


class CustomAdminEmailHandlerTestCase(SimpleTestCase):
    """Tests for the sanitized, de-duplicated admin email handler."""

    def setUp(self):
        super().setUp()
        self.handler = log.CustomAdminEmailHandler()
        send_email_patcher = mock.patch.object(log, "send_email")
        self.send_email = send_email_patcher.start()
        self.addCleanup(send_email_patcher.stop)
        for name, value in (
            ("EMAIL_ENABLED", True),
            ("EMAIL_SENDER", "sender@example.com"),
            ("EMAIL_ADMIN_LIST", ["admin@example.com"]),
        ):
            patcher = mock.patch.object(log, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_sends_generic_notice_without_traceback_content(self):
        exc_info = (ValueError, ValueError("secret detail from the traceback"), None)
        self.handler.emit(make_record(exc_info=exc_info))

        self.assertEqual(self.send_email.call_count, 1)
        subject, body = self.send_email.call_args.args[:2]
        self.assertEqual(subject, "An error occurred on RT Projects: ValueError")
        self.assertIn("An error has occurred on RT Projects", body)
        self.assertNotIn("secret detail from the traceback", body)

    def test_duplicate_error_within_window_is_suppressed(self):
        exc_info = (ConnectionError, ConnectionError("Error 111 connecting to redis"), None)
        self.handler.emit(make_record(exc_info=exc_info))
        self.handler.emit(make_record(exc_info=exc_info))
        self.handler.emit(make_record(exc_info=exc_info))

        self.assertEqual(self.send_email.call_count, 1)

    def test_suppressed_occurrences_are_reported_on_the_next_notice(self):
        exc_info = (ConnectionError, ConnectionError("Error 111 connecting to redis"), None)
        with mock.patch.object(log, "monotonic", side_effect=[0.0, 10.0, 700.0]):
            self.handler.emit(make_record(exc_info=exc_info))
            self.handler.emit(make_record(exc_info=exc_info))
            self.handler.emit(make_record(exc_info=exc_info))

        self.assertEqual(self.send_email.call_count, 2)
        second_body = self.send_email.call_args.args[1]
        self.assertIn("This error occurred 1 more times since the previous notice", second_body)

    def test_distinct_errors_are_not_deduplicated(self):
        self.handler.emit(make_record(exc_info=(ValueError, ValueError("first"), None)))
        self.handler.emit(make_record(exc_info=(ValueError, ValueError("second"), None)))

        self.assertEqual(self.send_email.call_count, 2)

    def test_records_without_exceptions_deduplicate_on_the_message(self):
        self.handler.emit(make_record("Failed to sync allocation 1"))
        self.handler.emit(make_record("Failed to sync allocation 1"))

        self.assertEqual(self.send_email.call_count, 1)

    def test_ignored_errors_are_never_emailed(self):
        self.handler.emit(make_record("Service Unavailable: /health/"))
        self.handler.emit(make_record("Invalid HTTP_HOST header: evil.example.com"))

        self.send_email.assert_not_called()

    def test_database_error_gets_a_specific_notice(self):
        exc_info = (Exception, Exception('(1045, "Access denied for user")'), None)
        self.handler.emit(make_record(exc_info=exc_info))

        body = self.send_email.call_args.args[1]
        self.assertIn("A database access error has occurred", body)

    def test_email_disabled_sends_nothing(self):
        with mock.patch.object(log, "EMAIL_ENABLED", False):
            self.handler.emit(make_record(exc_info=(ValueError, ValueError("boom"), None)))

        self.send_email.assert_not_called()

    def test_configured_source_name_beats_the_request_host(self):
        request = mock.Mock()
        request.get_host.return_value = "rt-dev.uits.iu.edu"
        with mock.patch.object(log, "ERROR_EMAIL_SOURCE_NAME", "rt-prod-old"):
            self.handler.emit(make_record(request=request))

        body = self.send_email.call_args.args[1]
        self.assertIn("The error was logged on rt-prod-old.", body)
        self.assertNotIn("rt-dev.uits.iu.edu", body)

    def test_request_host_is_used_when_no_source_name_is_configured(self):
        request = mock.Mock()
        request.get_host.return_value = "rt-dev.uits.iu.edu"
        self.handler.emit(make_record(request=request))

        body = self.send_email.call_args.args[1]
        self.assertIn("The error was logged on rt-dev.uits.iu.edu.", body)

    def test_machine_hostname_is_the_last_resort(self):
        self.handler.emit(make_record("Some background-task failure"))

        body = self.send_email.call_args.args[1]
        self.assertRegex(body, r"The error was logged on .+\.")

    def test_a_mail_failure_does_not_propagate_into_the_caller(self):
        self.send_email.side_effect = Exception("SMTP down")

        with mock.patch.object(logging, "raiseExceptions", False):
            self.handler.emit(make_record(exc_info=(ValueError, ValueError("boom"), None)))

        self.send_email.assert_called_once()
