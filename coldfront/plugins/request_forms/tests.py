# SPDX-FileCopyrightText: (C) ColdFront Authors
#
# SPDX-License-Identifier: AGPL-3.0-or-later

from unittest import mock

from django.contrib.auth.models import User
from django.core import mail
from django.http import HttpResponse
from django.test import TestCase, override_settings
from django.urls import include, path

from coldfront.plugins.request_forms.views import get_request_form_recipients

SOFTWARE_REQUEST_DATA = {
    "software_name": "GROMACS",
    "destination": "Quartz",
    "software_version": "2024.1",
    "vendor_url": "https://www.gromacs.org",
    "confirmed_users": 5,
    "use_case": "Molecular dynamics simulations",
}

STATS_REQUEST_DATA = {
    "description": "Job usage per PI",
    "question_addressed": "How many jobs are run each month?",
    "deadline": "2026-01-31",
}


def home(request):
    """Stub for the "home" URL so form_valid redirects can resolve."""
    return HttpResponse()


urlpatterns = [
    path("", home, name="home"),
    path("request_forms/", include("coldfront.plugins.request_forms.urls")),
]


class GetRequestFormRecipientsTestCase(TestCase):
    def test_string_recipient_is_wrapped_in_list(self):
        with (
            mock.patch(
                "coldfront.plugins.request_forms.views.REQUEST_FORMS_EMAILS", {"software_form": "hpc@example.com"}
            ),
            self.assertLogs("coldfront.plugins.request_forms.views", level="WARNING") as logs,
        ):
            self.assertEqual(get_request_form_recipients("software_form"), ["hpc@example.com"])

        self.assertIn("REQUEST_FORMS_EMAILS['software_form']", logs.output[0])

    def test_list_recipients_are_kept(self):
        with (
            mock.patch(
                "coldfront.plugins.request_forms.views.REQUEST_FORMS_EMAILS",
                {"software_form": ["hpc1@example.com", "hpc2@example.com"]},
            ),
            self.assertNoLogs("coldfront.plugins.request_forms.views", level="WARNING"),
        ):
            self.assertEqual(get_request_form_recipients("software_form"), ["hpc1@example.com", "hpc2@example.com"])

    def test_empty_recipients_are_filtered(self):
        with mock.patch(
            "coldfront.plugins.request_forms.views.REQUEST_FORMS_EMAILS",
            {"software_form": "", "stats_form": ["hpc1@example.com", ""]},
        ):
            self.assertEqual(get_request_form_recipients("software_form"), [])
            self.assertEqual(get_request_form_recipients("stats_form"), ["hpc1@example.com"])

    def test_unknown_form_returns_empty_list(self):
        with mock.patch("coldfront.plugins.request_forms.views.REQUEST_FORMS_EMAILS", {}):
            self.assertEqual(get_request_form_recipients("software_form"), [])


@override_settings(ROOT_URLCONF="coldfront.plugins.request_forms.tests")
class SoftwareRequestViewTestCase(TestCase):
    def setUp(self):
        super().setUp()
        self.user = User.objects.create_superuser(username="superuser", email="pi@example.com", password="password")
        self.client.force_login(self.user)

    @mock.patch("coldfront.core.utils.mail.EMAIL_ENABLED", True)
    @mock.patch("coldfront.plugins.request_forms.views.REQUEST_FORMS_EMAILS", {"software_form": "hpc@example.com"})
    def test_software_request_sends_email(self):
        response = self.client.post("/request_forms/software-request", SOFTWARE_REQUEST_DATA)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["hpc@example.com"])
        self.assertEqual(mail.outbox[0].from_email, "pi@example.com")

    @mock.patch("coldfront.core.utils.mail.EMAIL_ENABLED", False)
    @mock.patch("coldfront.plugins.request_forms.views.REQUEST_FORMS_EMAILS", {"software_form": "hpc@example.com"})
    def test_software_request_skips_email_when_disabled(self):
        response = self.client.post("/request_forms/software-request", SOFTWARE_REQUEST_DATA)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 0)


@override_settings(ROOT_URLCONF="coldfront.plugins.request_forms.tests")
class StatsRequestViewTestCase(TestCase):
    def setUp(self):
        super().setUp()
        self.user = User.objects.create_superuser(username="superuser", email="pi@example.com", password="password")
        self.client.force_login(self.user)

    @mock.patch("coldfront.core.utils.mail.EMAIL_ENABLED", True)
    @mock.patch("coldfront.plugins.request_forms.views.REQUEST_FORMS_EMAILS", {"stats_form": "stats@example.com"})
    def test_stats_request_sends_email(self):
        response = self.client.post("/request_forms/stats-request", STATS_REQUEST_DATA)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["stats@example.com"])
        self.assertEqual(mail.outbox[0].from_email, "pi@example.com")
