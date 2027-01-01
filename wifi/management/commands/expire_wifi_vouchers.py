from django.core.management.base import BaseCommand

from wifi.services.vouchers import expire_due_wifi_vouchers


class Command(BaseCommand):
    help = "Expire due guest Wi-Fi vouchers and disconnect their router sessions."

    def handle(self, *args, **options):
        expired_count = expire_due_wifi_vouchers()
        self.stdout.write(
            self.style.SUCCESS(
                f"Expired {expired_count} Wi-Fi voucher(s)."
            )
        )
