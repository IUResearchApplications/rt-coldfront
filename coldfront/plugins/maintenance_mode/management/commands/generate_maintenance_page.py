import logging
import pathlib

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.contrib.messages.storage import default_storage
from django.contrib.sessions.backends.signed_cookies import SessionStore
from django.core.management.base import BaseCommand
from django.http import HttpRequest
from django.template.loader import render_to_string

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = (
        "Renders maintenance_mode/503.html to a static HTML file so the "
        "reverse proxy can serve a fully branded maintenance page while the "
        "application container is stopped"
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "-o",
            "--output",
            help=("Path to write the HTML file to (default: MAINTENANCE_MODE_HTML_PATH)"),
        )

    def handle(self, *args, **options):
        output = options.get("output")
        if output:
            output_path = pathlib.Path(output).expanduser()
        else:
            output_path = pathlib.Path(settings.MAINTENANCE_MODE_HTML_PATH).expanduser()

        # A bare HttpRequest is enough for render_to_string to build a RequestContext and run the project's context
        # processors without touching the database.
        request = HttpRequest()
        request.user = AnonymousUser()
        request.session = SessionStore()
        request._messages = default_storage(request)

        html = render_to_string("maintenance_mode/503.html", request=request)

        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(html)

        self.stdout.write(self.style.SUCCESS(f"Maintenance page written to {output_path}"))
