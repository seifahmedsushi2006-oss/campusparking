from django.core.management.base import BaseCommand
from django.db import transaction
from parking.models import User, Zone, ViolationCategory


class Command(BaseCommand):
    help = "Create missing demo accounts, zones and categories."

    @transaction.atomic
    def handle(self, *args, **options):
        for role, _ in User.ROLES:
            name = role + "1"
            if not User.objects.filter(username=name).exists():
                User.objects.create_user(username=name, role=role, password="pass123")
        for name, capacity in [("Zone A - Engineering", 2), ("Zone B - Science", 5)]:
            Zone.objects.get_or_create(name=name, defaults={"capacity": capacity})
        for code, amount in [("NO_PERMIT", 100), ("BAD_PARKING", 150)]:
            ViolationCategory.objects.get_or_create(code=code, defaults={"amount": amount})
        self.stdout.write("Demo data ready.")
