from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import connections, transaction, IntegrityError, DatabaseError
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from . import services as s
from .models import (User, Vehicle, Zone, Permit, GateEvent, ParkingStay, Fine,
                     AuditRecord, Violation, ViolationCategory, VisitorPass)


class Fixtures:
    def setUp(self):
        for role, _ in User.ROLES:
            setattr(self, role, User.objects.create_user(username=role, role=role))
        self.zone = Zone.objects.create(name="Engineering", capacity=1)

    def act(self, user, action, **fields):
        s.perform(user, {"action": action, **fields})

    def vehicle(self, user, plate):
        self.act(user, "register", plate=plate)
        car = Vehicle.objects.get(plate=plate)
        self.act(self.admin, "review", kind="vehicle", id=car.pk, decision="approve")
        car.refresh_from_db()
        return car

    def permit(self, user, plate):
        car = self.vehicle(user, plate)
        self.act(user, "apply", id=car.pk, zone=self.zone.pk)
        permit = Permit.objects.get(vehicle=car)
        self.act(self.admin, "review", kind="permit", id=permit.pk, decision="approve")
        permit.refresh_from_db()
        return permit

    def move(self, event_id, plate="A", direction="Entry"):
        return s.gate(self.security, settings.GATE_KEY, event_id, direction, plate, self.zone.pk)[0]

    def count(self):
        self.zone.refresh_from_db()
        return self.zone.occupied


class Acceptance(Fixtures, TestCase):
    def test_AT02_registration(self):
        self.act(self.student, "register", plate=" a- b 12 ")
        car = Vehicle.objects.get()
        self.assertEqual((car.plate, car.status), ("AB12", "Pending Verification"))
        with self.assertRaises(s.RuleError):
            self.act(self.staff, "register", plate="AB-12")
        self.act(self.student, "register", plate="B")
        with self.assertRaises(s.RuleError):
            self.act(self.student, "register", plate="C")

    def test_AT05_expiry(self):
        permit = self.permit(self.student, "A")
        self.assertEqual(permit.ends - permit.starts, timedelta(days=120))
        with patch("parking.services.timezone.now", return_value=permit.ends):
            self.assertEqual(self.move("late"), "Deny")
        permit.refresh_from_db()
        self.assertEqual(permit.status, "Expired")

    def test_AT10_replay(self):
        self.permit(self.student, "A")
        self.permit(self.staff, "B")
        self.assertEqual(self.move("a"), "Allow")
        self.assertEqual(self.move("b", "B"), "Deny")
        self.assertEqual(self.move("a"), "Allow")
        self.assertEqual(self.count(), 1)
        self.assertEqual(GateEvent.objects.count(), 2)

    def test_AT11_exit(self):
        permit = self.permit(self.student, "A")
        self.assertEqual(self.move("in"), "Allow")
        self.assertEqual(self.move("wrong", "B", "Exit"), "Review Required")
        self.assertEqual(self.count(), 1)
        with patch("parking.services.timezone.now", return_value=permit.ends):
            self.assertEqual(self.move("out", direction="Exit"), "Allow")
        self.assertEqual(self.move("out", direction="Exit"), "Allow")
        self.assertEqual(self.move("again", direction="Exit"), "Review Required")
        self.assertEqual(self.count(), 0)

    def test_AT13_snapshot_and_reference(self):
        category = ViolationCategory.objects.create(code="BAD", amount=100)
        for plate in ("A", "B"):
            self.act(self.officer, "report", plate=plate, category=category.pk)
            case = Violation.objects.get(plate=plate)
            self.act(self.admin, "resolve", id=case.pk, decision="confirm")
        self.act(self.admin, "catalog", id=category.pk, amount="200.00", active="on")
        first, second = Fine.objects.order_by("pk")
        self.assertEqual((first.status, first.amount), ("Unpaid", 100))
        with self.assertRaises(IntegrityError), transaction.atomic():
            Fine.objects.filter(pk=first.pk).update(amount=99)
        with self.assertRaises(s.RuleError):
            self.act(self.admin, "pay", id=first.pk, reference=" ")
        self.act(self.admin, "pay", id=first.pk, reference="R1")
        first.refresh_from_db()
        self.assertEqual(first.status, "Paid")
        with self.assertRaises(s.RuleError):
            self.act(self.admin, "pay", id=second.pk, reference="R1")

    def test_AT18_archival(self):
        permit = self.permit(self.student, "A")
        other = self.vehicle(self.student, "B")
        self.act(self.student, "archive", id=other.pk)
        other.refresh_from_db()
        self.assertEqual(other.status, "Archived")
        self.act(self.student, "register", plate="C")
        with self.assertRaises(s.RuleError):
            self.act(self.student, "archive", id=permit.vehicle_id)
        self.assertEqual(self.move("in"), "Allow")
        Permit.objects.update(status="Expired")
        with self.assertRaises(s.RuleError):
            self.act(self.student, "archive", id=permit.vehicle_id)

    def test_visit(self):
        start = (timezone.now() + timedelta(hours=2)).replace(microsecond=0)
        fields = dict(plate="V", zone=self.zone.pk, starts=start, ends=start + timedelta(hours=12))
        with self.assertRaises(PermissionDenied):
            self.act(self.student, "visitor", **fields)
        self.act(self.staff, "visitor", **fields)
        with self.assertRaises(s.RuleError):
            self.act(self.staff, "visitor", **fields)
        self.act(self.admin, "review", kind="visit", id=VisitorPass.objects.get().pk, decision="approve")
        with patch("parking.services.timezone.now", return_value=start):
            self.assertEqual(self.move("v1", "V"), "Allow")
            self.assertEqual(self.move("v2", "V", "Exit"), "Allow")
            self.assertEqual(self.move("v3", "V"), "Deny")

    def test_controller_and_rollback(self):
        self.permit(self.student, "A")
        self.assertEqual(s.gate(self.security, "", "bad", "Entry", "A", self.zone.pk)[0], "Deny")
        with patch("parking.services.audit", side_effect=DatabaseError):
            self.assertEqual(self.move("broken"), "Deny")
        self.assertEqual(self.count(), 0)
        self.assertFalse(ParkingStay.objects.exists())
        self.assertFalse(GateEvent.objects.exists())

    def test_views_and_privacy(self):
        self.assertEqual(self.client.get("/login/").status_code, 200)
        self.permit(self.student, "SECRET42")
        for role, _ in User.ROLES:
            self.client.force_login(getattr(self, role))
            page = self.client.get("/")
            self.assertEqual(page.status_code, 200)
            if role in ("staff", "security", "officer"):
                self.assertNotContains(page, "SECRET42")
            self.assertEqual(self.client.get("/gate/").status_code,
                             200 if role in ("admin", "security") else 403)


class ConcurrentGate(Fixtures, TransactionTestCase):
    # Separate connections must see committed setup rows.
    def test_AT10_last_space(self):
        self.permit(self.student, "A")
        self.permit(self.staff, "B")
        barrier = Barrier(2)

        def compete(plate):
            try:
                barrier.wait(timeout=10)
                return self.move(plate, plate)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(compete, ["A", "B"]))
        self.assertCountEqual(results, ["Allow", "Deny"])
        self.assertEqual(self.count(), 1)
        self.assertEqual(ParkingStay.objects.count(), 1)
        self.assertEqual(GateEvent.objects.count(), 2)
        self.assertEqual(AuditRecord.objects.filter(gate__isnull=False).count(), 2)
        self.assertEqual(self.move("A", "A"), results[0])
        self.assertEqual(self.count(), 1)
