# SPDX-FileCopyrightText: (C) ColdFront Authors
#
# SPDX-License-Identifier: AGPL-3.0-or-later

import logging
from unittest import mock

from django.db.utils import OperationalError
from django.test import SimpleTestCase

from coldfront.core.utils import log


class StubTimer:
    """Stands in for threading.Timer so tests can flush manually."""

    def __init__(self, interval, function):
        self.interval = interval
        self.function = function
        self.started = False

    def start(self):
        self.started = True


def make_record(message="Internal Server Error: /path/", exc_info=None, request=None, name="django.request"):
    """Return a LogRecord like the ones the named logger would emit."""
    record = logging.LogRecord(
        name=name,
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
    """Tests for the sanitized, batched admin email handler."""

    def setUp(self):
        super().setUp()
        self.handler = log.CustomAdminEmailHandler()
        send_email_patcher = mock.patch.object(log, "send_email")
        self.send_email = send_email_patcher.start()
        self.addCleanup(send_email_patcher.stop)
        timer_patcher = mock.patch.object(log, "Timer", StubTimer)
        timer_patcher.start()
        self.addCleanup(timer_patcher.stop)
        for name, value in (
            ("EMAIL_ENABLED", True),
            ("EMAIL_SENDER", "sender@example.com"),
            ("EMAIL_ADMIN_LIST", ["admin@example.com"]),
        ):
            patcher = mock.patch.object(log, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def emit(self, *args, **kwargs):
        """Feed a record through handle(), so handler filters apply as in production."""
        self.handler.handle(make_record(*args, **kwargs))

    def flush(self):
        """Flush the handler's batch, as the flush timer would."""
        self.handler._flush()

    def test_errors_are_batched_until_the_window_elapses(self):
        exc_info = (ValueError, ValueError("boom"), None)
        self.emit(exc_info=exc_info)

        self.send_email.assert_not_called()
        self.assertTrue(self.handler._flush_timer.started)
        self.assertEqual(self.handler._flush_timer.interval, log.ERROR_EMAIL_BATCH_WINDOW)

        self.flush()
        self.assertEqual(self.send_email.call_count, 1)
        self.assertIsNone(self.handler._flush_timer)

    def test_repeated_errors_share_a_single_flush_timer(self):
        exc_info = (ValueError, ValueError("boom"), None)
        with mock.patch.object(log, "Timer") as timer:
            self.emit(exc_info=exc_info)
            self.emit(exc_info=exc_info)

        timer.assert_called_once_with(log.ERROR_EMAIL_BATCH_WINDOW, self.handler._flush)

    def test_sends_generic_notice_without_traceback_content(self):
        exc_info = (ValueError, ValueError("secret detail from the traceback"), None)
        self.emit(exc_info=exc_info)
        self.flush()

        self.assertEqual(self.send_email.call_count, 1)
        subject, body = self.send_email.call_args.args[:2]
        self.assertEqual(subject, "An error occurred on RT Projects: ValueError")
        self.assertIn("An error has occurred on RT Projects", body)
        self.assertNotIn("secret detail from the traceback", body)

    def test_duplicates_within_a_batch_are_grouped_into_one_email(self):
        exc_info = (ConnectionError, ConnectionError("Error 111 connecting to redis"), None)
        for _ in range(3):
            self.emit(exc_info=exc_info)
        self.flush()

        self.assertEqual(self.send_email.call_count, 1)
        body = self.send_email.call_args.args[1]
        self.assertIn("This error occurred 3 times.", body)

    def test_suppressed_occurrences_are_reported_on_the_next_notice(self):
        exc_info = (ConnectionError, ConnectionError("Error 111 connecting to redis"), None)
        with mock.patch.object(log, "monotonic", side_effect=[0.0, 0.0, 10.0, 700.0, 700.0]):
            self.emit(exc_info=exc_info)
            self.flush()
            self.emit(exc_info=exc_info)
            self.emit(exc_info=exc_info)
            self.flush()

        self.assertEqual(self.send_email.call_count, 2)
        second_body = self.send_email.call_args.args[1]
        self.assertIn("This error occurred 2 times since the previous notice", second_body)

    def test_distinct_errors_are_grouped_into_a_single_digest(self):
        self.emit(exc_info=(ValueError, ValueError("first"), None))
        self.emit(exc_info=(ValueError, ValueError("second"), None))
        self.flush()

        self.assertEqual(self.send_email.call_count, 1)
        subject, body = self.send_email.call_args.args[:2]
        self.assertEqual(subject, "2 errors occurred on RT Projects (ValueError)")
        self.assertIn("- ValueError: 2 occurrences", body)
        self.assertNotIn("first", body)
        self.assertNotIn("second", body)

    def test_digest_reports_each_exception_class_with_its_count(self):
        for message in ("one", "two", "three"):
            self.emit(exc_info=(ConnectionError, ConnectionError(message), None))
        self.emit(exc_info=(ValueError, ValueError("boom"), None))
        self.flush()

        self.assertEqual(self.send_email.call_count, 1)
        subject, body = self.send_email.call_args.args[:2]
        self.assertEqual(subject, "4 errors occurred on RT Projects (ConnectionError, ValueError)")
        self.assertIn("- ConnectionError: 3 occurrences", body)
        self.assertIn("- ValueError: 1 occurrence", body)

    def test_digest_reports_where_errors_came_from(self):
        self.emit(exc_info=(ValueError, ValueError("one"), None))
        self.emit(exc_info=(ValueError, ValueError("two"), None))
        self.emit("Task failed", name="django-q")
        self.flush()

        body = self.send_email.call_args.args[1]
        self.assertIn("Logged from django.request (2), django-q (1).", body)

    def test_records_without_exceptions_deduplicate_on_the_message(self):
        self.emit("Failed to sync allocation 1")
        self.emit("Failed to sync allocation 1")
        self.flush()

        self.assertEqual(self.send_email.call_count, 1)
        subject, body = self.send_email.call_args.args[:2]
        self.assertEqual(subject, "An error occurred on RT Projects")
        self.assertIn("This error occurred 2 times.", body)

    def test_ignored_errors_are_never_emailed(self):
        self.emit("Service Unavailable: /health/")
        self.emit("Invalid HTTP_HOST header: evil.example.com")
        self.flush()

        self.send_email.assert_not_called()

    def test_mail_module_errors_are_never_emailed(self):
        self.emit(
            "Failed to send email from sender@example.com with subject An error occurred on RT Projects",
            name="coldfront.core.utils.mail",
        )
        self.flush()

        self.send_email.assert_not_called()

    def test_adjacent_logger_names_are_still_emailed(self):
        self.emit("Something broke", name="coldfront.core.utils.mailer")
        self.flush()

        self.assertEqual(self.send_email.call_count, 1)

    def test_database_error_gets_a_specific_notice(self):
        exc_info = (Exception, Exception('(1045, "Access denied for user")'), None)
        self.emit(exc_info=exc_info)
        self.flush()

        body = self.send_email.call_args.args[1]
        self.assertIn("A database access error has occurred", body)

    def test_database_error_by_type_is_flagged_without_a_code(self):
        exc_info = (OperationalError, OperationalError("connection to server failed: Connection refused"), None)
        self.emit(exc_info=exc_info)
        self.flush()

        body = self.send_email.call_args.args[1]
        self.assertIn("A database access error has occurred", body)

    def test_unrelated_numbers_are_not_classified_as_database_errors(self):
        exc_info = (ValueError, ValueError("invoice 10450 rejected on port 20020"), None)
        self.emit(exc_info=exc_info)
        self.flush()

        body = self.send_email.call_args.args[1]
        self.assertIn("An error has occurred", body)
        self.assertNotIn("A database access error", body)

    def test_email_disabled_sends_nothing(self):
        with mock.patch.object(log, "EMAIL_ENABLED", False):
            self.emit(exc_info=(ValueError, ValueError("boom"), None))
        self.flush()

        self.send_email.assert_not_called()

    def test_configured_source_name_beats_the_request_host(self):
        request = mock.Mock()
        request.get_host.return_value = "rt-dev.uits.iu.edu"
        request.method = "GET"
        request.path = "/allocation/123/"
        with mock.patch.object(log, "ERROR_EMAIL_SOURCE_NAME", "rt-prod-old"):
            self.emit(request=request)
        self.flush()

        body = self.send_email.call_args.args[1]
        self.assertIn("The error was logged on rt-prod-old by django.request (GET /allocation/123/).", body)
        self.assertNotIn("rt-dev.uits.iu.edu", body)

    def test_request_host_is_used_when_no_source_name_is_configured(self):
        request = mock.Mock()
        request.get_host.return_value = "rt-dev.uits.iu.edu"
        request.method = "POST"
        request.path = "/project/42/"
        self.emit(request=request)
        self.flush()

        body = self.send_email.call_args.args[1]
        self.assertIn("The error was logged on rt-dev.uits.iu.edu by django.request (POST /project/42/).", body)

    def test_background_task_errors_name_the_django_q_logger(self):
        self.emit("Task failed", name="django-q")
        self.flush()

        body = self.send_email.call_args.args[1]
        self.assertIn("by django-q.", body)

    def test_machine_hostname_is_the_last_resort(self):
        self.emit("Some background-task failure")
        self.flush()

        body = self.send_email.call_args.args[1]
        self.assertRegex(body, r"The error was logged on .+\.")

    def test_a_failed_digest_is_retried_on_the_next_window(self):
        self.send_email.side_effect = Exception("SMTP down")
        self.emit(exc_info=(ValueError, ValueError("boom"), None))

        self.flush()
        self.assertEqual(self.send_email.call_count, 1)

        self.send_email.side_effect = None
        self.flush()
        self.assertEqual(self.send_email.call_count, 2)
        subject, _ = self.send_email.call_args.args[:2]
        self.assertEqual(subject, "An error occurred on RT Projects: ValueError")
