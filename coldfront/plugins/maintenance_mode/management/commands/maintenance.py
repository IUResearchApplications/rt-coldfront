from django.core.management.base import BaseCommand

from coldfront.plugins.maintenance_mode import utils


class Command(BaseCommand):
    help = (
        "Manages the phases of a maintenance window:\n"
        "  start  - hard stop at the reverse proxy; no requests reach the app\n"
        "  verify - app-level 503 only; superusers can log in and test the site\n"
        "  finish - remove all flags; the site is fully open\n"
        "  status - show which flags are currently present"
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "phase",
            choices=("start", "verify", "finish", "status"),
            help="start/verify/finish drive the window; status shows the flags",
        )

    def handle(self, *args, **options):
        phase = options["phase"]

        if phase == "start":
            # Arm the app flag first so a failure partway through still leaves protection in place; the proxy flag goes
            # up last.
            utils.set_maintenance_mode_status(True)
            utils.set_proxy_maintenance_flag(True)
            self.stdout.write(
                self.style.WARNING(
                    "Hard stop enabled: the reverse proxy is answering 503 for all requests. Next: bring up the "
                    "updated container, then run 'manage.py maintenance verify' to smoke-test as a superuser."
                )
            )
        elif phase == "verify":
            # Same ordering discipline: arm the app flag before opening the proxy, so users never reach untested changes
            # if something fails.
            utils.set_maintenance_mode_status(True)
            utils.set_proxy_maintenance_flag(False)
            self.stdout.write(
                self.style.WARNING(
                    "Soft maintenance: users get the 503 page while superusers and /admin bypass it. When testing is "
                    "done, run 'manage.py maintenance finish'."
                )
            )
        elif phase == "finish":
            utils.set_proxy_maintenance_flag(False)
            utils.set_maintenance_mode_status(False)
            self.stdout.write(self.style.SUCCESS("All maintenance flags removed; the site is fully open."))
        else:
            proxy_flag = utils.get_proxy_maintenance_flag()
            app_flag = utils.get_maintenance_mode_status()
            self.stdout.write(f"Proxy hard stop (maintenance_on): {'ON' if proxy_flag else 'off'}")
            self.stdout.write(f"App-level 503 (maintenance_mode.on): {'ON' if app_flag else 'off'}")
            if proxy_flag:
                self.stdout.write("Phase: hard stop - nothing reaches the app.")
            elif app_flag:
                self.stdout.write("Phase: verify - users get 503; superusers can test.")
            else:
                self.stdout.write("Phase: open - no maintenance flags present.")
