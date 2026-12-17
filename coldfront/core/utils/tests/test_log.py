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


class FakeCache:
    """A dict-backed stand-in for the Django cache with the operations the handler uses."""

    def __init__(self):
        self.store = {}

    def add(self, key, value, timeout=None):
        if key in self.store:
            return False
        self.store[key] = value
        return True

    def get(self, key, default=None):
        return self.store.get(key, default)

    def set(self, key, value, timeout=None):
        self.store[key] = value

    def incr(self, key, delta=1):
        if key not in self.store:
            raise ValueError(f"Key {key!r} not found")
        self.store[key] += delta
        return self.store[key]

    def delete(self, key):
        self.store.pop(key, None)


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
        cache_patcher = mock.patch.object(log, "cache", FakeCache())
        cache_patcher.start()
        self.addCleanup(cache_patcher.stop)
        self.cache = log.cache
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
        fingerprint = "ConnectionError: Error 111 connecting to redis"
        with mock.patch.object(log, "monotonic", side_effect=[0.0, 700.0]):
            self.emit(exc_info=exc_info)
            self.flush()
            # While this process's claim lapsed, another worker suppressed two
            # occurrences; the next notice reports them with its own.
            self.cache.store[self.handler._cache_key(fingerprint, "tally")] = 2
            self.cache.store.pop(self.handler._cache_key(fingerprint, "claim"))
            self.emit(exc_info=exc_info)
            self.flush()

        self.assertEqual(self.send_email.call_count, 2)
        second_body = self.send_email.call_args.args[1]
        self.assertIn("This error occurred 3 times since the previous notice", second_body)

    def test_the_same_error_flushed_by_another_worker_is_suppressed(self):
        exc_info = (ValueError, ValueError("boom"), None)
        fingerprint = "ValueError: boom"
        # Another worker already claimed this error for its suppression window.
        self.cache.add(self.handler._cache_key(fingerprint, "claim"), 1, log.ERROR_EMAIL_SUPPRESSION_WINDOW)
        self.emit(exc_info=exc_info)
        self.emit(exc_info=exc_info)
        self.flush()

        self.send_email.assert_not_called()
        tally_key = self.handler._cache_key(fingerprint, "tally")
        self.assertEqual(self.cache.store[tally_key], 2)

    def test_a_broken_cache_falls_back_to_per_process_suppression(self):
        exc_info = (ValueError, ValueError("boom"), None)
        broken_cache = mock.Mock()
        broken_cache.get.side_effect = Exception("cache down")
        with (
            mock.patch.object(log, "cache", broken_cache),
            mock.patch.object(log, "monotonic", side_effect=[0.0, 10.0, 700.0]),
        ):
            self.emit(exc_info=exc_info)
            self.flush()
            self.emit(exc_info=exc_info)
            self.flush()
            self.emit(exc_info=exc_info)
            self.flush()

        self.assertEqual(self.send_email.call_count, 2)
        second_body = self.send_email.call_args.args[1]
        self.assertIn("This error occurred 2 times since the previous notice", second_body)

    def test_suppressed_occurrences_survive_a_failed_send(self):
        exc_info = (ValueError, ValueError("boom"), None)
        claim_key = self.handler._cache_key("ValueError: boom", "claim")
        tally_key = self.handler._cache_key("ValueError: boom", "tally")
        self.emit(exc_info=exc_info)
        self.emit(exc_info=exc_info)
        self.flush()
        # Other workers suppressed five occurrences while the claim lapsed.
        self.cache.store[tally_key] = 5
        self.cache.store.pop(claim_key)
        # This worker wins the claim but cannot deliver the notice.
        self.send_email.side_effect = Exception("SMTP down")
        self.emit(exc_info=exc_info)
        self.flush()
        self.send_email.side_effect = None
        # Another worker now holds the claim, so the retry loses and folds its
        # batch and the consumed tally back into the shared tally.
        self.cache.add(claim_key, 1, log.ERROR_EMAIL_SUPPRESSION_WINDOW)
        self.emit(exc_info=exc_info)
        self.flush()
        self.cache.store.pop(claim_key)
        self.emit(exc_info=exc_info)
        self.flush()

        self.assertEqual(self.send_email.call_count, 3)
        last_body = self.send_email.call_args.args[1]
        self.assertIn("This error occurred 8 times since the previous notice", last_body)

    def test_suppressed_occurrences_survive_the_cache_fallback(self):
        exc_info = (ValueError, ValueError("boom"), None)
        claim_key = self.handler._cache_key("ValueError: boom", "claim")
        tally_key = self.handler._cache_key("ValueError: boom", "tally")
        with mock.patch.object(log, "monotonic", side_effect=[0.0, 100.0, 200.0, 800.0]):
            self.emit(exc_info=exc_info)
            self.emit(exc_info=exc_info)
            self.flush()
            # Other workers suppressed four occurrences while the claim lapsed.
            self.cache.store[tally_key] = 4
            self.cache.store.pop(claim_key)
            # This worker wins the claim but cannot deliver the notice.
            self.send_email.side_effect = Exception("SMTP down")
            self.emit(exc_info=exc_info)
            self.flush()
            # The cache then dies before the retry: the batch and the tally it
            # consumed fold into the per-process state until the window lapses.
            broken_cache = mock.Mock()
            broken_cache.get.side_effect = Exception("cache down")
            with mock.patch.object(log, "cache", broken_cache):
                self.flush()
                self.send_email.side_effect = None
                self.emit(exc_info=exc_info)
                self.flush()

        self.assertEqual(self.send_email.call_count, 3)
        last_body = self.send_email.call_args.args[1]
        self.assertIn("This error occurred 6 times since the previous notice", last_body)

    def test_requeued_batches_combine_their_suppressed_tallies(self):
        pending = log._PendingNotice(
            count=2,
            suppressed=7,
            label=None,
            is_database=False,
            source="s",
            origin="o",
            had_previous=False,
        )
        requeued = log._PendingNotice(
            count=3,
            suppressed=5,
            label=None,
            is_database=False,
            source="s",
            origin="o",
            had_previous=True,
        )
        self.handler._pending["ValueError: boom"] = pending
        self.handler._requeue_locked({"ValueError: boom": requeued})

        merged = self.handler._pending["ValueError: boom"]
        self.assertEqual(merged.count, 5)
        self.assertEqual(merged.suppressed, 12)
        self.assertTrue(merged.had_previous)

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
        # The failed send must not keep the claim, or the retry would be suppressed.
        self.assertNotIn(self.handler._cache_key("ValueError: boom", "claim"), self.cache.store)

        self.send_email.side_effect = None
        self.flush()
        self.assertEqual(self.send_email.call_count, 2)
        subject, _ = self.send_email.call_args.args[:2]
        self.assertEqual(subject, "An error occurred on RT Projects: ValueError")
