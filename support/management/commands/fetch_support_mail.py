import time

from django.conf import settings
from django.core.management.base import BaseCommand

from support import mail_in


class Command(BaseCommand):
    help = "Read new emails in the support mailbox and file them on their tickets (IMAP, SUPPORT_IMAP_*)."

    def add_arguments(self, parser):
        parser.add_argument("--every", type=int, default=0,
                            help="Keep running and check again every this many seconds (start.sh uses 120).")

    def handle(self, *args, every=0, **options):
        if not settings.SUPPORT_IMAP_HOST:
            self.stdout.write("SUPPORT_IMAP_HOST is not set: no mailbox to read.")
            return
        while True:
            try:
                results = mail_in.fetch()
                if results:
                    self.stdout.write(", ".join(results))
            except Exception as exc:  # a mail server hiccup must not stop the loop
                self.stderr.write(f"Support mailbox: {exc}")
            if not every:
                return
            time.sleep(every)
