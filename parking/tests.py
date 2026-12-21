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


class PhaseTwoCoverage(Fixtures, TestCase):
    def test_AT01_login_and_roles(self):
        self.student.set_password("sample-password")
        self.student.save()
        self.assertFalse(self.client.login(username="student", password="wrong"))
        self.assertTrue(self.client.login(username="student", password="sample-password"))
        self.assertEqual(self.client.post("/action/", {"action": "change_zone"}).status_code, 403)

    def test_AT03_review_reason(self):
        self.act(self.student, "register", plate="B")
        car = Vehicle.objects.get()
        review = dict(kind="vehicle", id=car.pk, decision="reject")
        with self.assertRaises(s.RuleError):
            self.act(self.admin, "review", **review)
        self.act(self.admin, "review", reason="Unreadable plate", **review)
        car.refresh_from_db()
        self.assertEqual((car.status, car.reason), ("Rejected", "Unreadable plate"))
        self.assertTrue(AuditRecord.objects.filter(actor=self.admin, result="Rejected").exists())

    def test_AT04_second_application(self):
        car = self.vehicle(self.student, "A")
        self.act(self.student, "apply", id=car.pk, zone=self.zone.pk)
        with self.assertRaises(s.RuleError):
            self.act(self.student, "apply", id=car.pk, zone=self.zone.pk)
        with self.assertRaises(s.RuleError):
            self.act(self.student, "archive", id=car.pk)
        self.assertEqual(Permit.objects.get().status, "Pending")

    def test_AT06_capacity_and_closure(self):
        self.permit(self.student, "A")
        self.assertEqual(self.move("entry"), "Allow")
        with self.assertRaises(s.RuleError):
            self.act(self.admin, "change_zone", id=self.zone.pk, capacity=0)
        self.act(self.admin, "change_zone", id=self.zone.pk, capacity=2)
        self.assertEqual(self.move("exit", direction="Exit"), "Allow")
        self.assertEqual(self.move("closed"), "Deny")

    def test_AT07_availability(self):
        self.act(self.admin, "change_zone", id=self.zone.pk, capacity=10, open="on")
        for plate in ["A", "B", "C"]:
            self.correction(plate)
        zone = s.zones().get()
        self.assertEqual((zone.occupied, zone.available), (3, 7))
        self.assertGreaterEqual(zone.updated, self.zone.updated)
        self.client.force_login(self.student)
        self.assertContains(self.client.get("/"), "Last updated")

    def test_AT08_duration(self):
        start = timezone.now() + timedelta(hours=2)
        with self.assertRaises(s.RuleError):
            self.act(self.staff, "visitor", zone=self.zone.pk, plate="V",
                     starts=start, ends=start + timedelta(hours=13))

    def test_AT09_tokens(self):
        start = timezone.now() + timedelta(hours=2)
        for plate in ("V1", "V2"):
            self.act(self.staff, "visitor", zone=self.zone.pk, plate=plate,
                     starts=start, ends=start + timedelta(hours=2))
            visit = VisitorPass.objects.get(plate=plate)
            self.assertIsNone(visit.token)
            self.act(self.admin, "review", kind="visit", id=visit.pk, decision="approve")
        tokens = set(VisitorPass.objects.values_list("token", flat=True))
        self.assertNotIn(None, tokens)
        self.assertEqual(len(tokens), 2)
        self.client.force_login(self.staff)
        self.assertContains(self.client.get("/"), str(tokens.pop()))

    def test_AT12_officer_only(self):
        cat = ViolationCategory.objects.create(code="BAD", amount=30)
        with self.assertRaises(PermissionDenied):
            self.act(self.student, "report", plate="A", category=cat.pk)
        self.act(self.officer, "report", plate="A", category=cat.pk)
        self.assertEqual(Violation.objects.get().status, "Reported")

    def correction(self, plate):
        self.act(self.admin, "open_missing_stay", id=self.zone.pk, plate=plate,
                 owner=self.student.username, incident="INC-" + plate, reason="Gate offline")

    def test_AT14_missing_stay(self):
        self.correction("A")
        with self.assertRaises(s.RuleError):
            self.correction("B")
        self.assertEqual(self.count(), 1)
        self.assertEqual(ParkingStay.objects.get().incident, "INC-A")
        self.assertEqual(AuditRecord.objects.get().action, "Open missing stay")
        self.assertEqual(self.move("out", direction="Exit"), "Allow")
        self.assertEqual(self.count(), 0)

    def test_AT15_audit_scope(self):
        self.permit(self.student, "A")
        self.assertEqual(self.move("deny", "B"), "Deny")
        row = s.audit_history(self.security).get()
        self.assertEqual((row.source, row.action, row.result), ("Gate controller", "Entry", "Deny"))
        self.assertTrue(s.audit_history(self.admin).filter(action="Review Permit", result="Active").exists())
        for person in (self.student, self.staff, self.officer):
            with self.assertRaises(PermissionDenied):
                s.audit_history(person)
            self.client.force_login(person)
            self.assertNotContains(self.client.get("/"), "Activity log")

    def test_AT16_personal_records(self):
        cat = ViolationCategory.objects.create(code="BAD", amount=50)
        for person, plate in [(self.student, "AAA"), (self.staff, "BBB")]:
            self.vehicle(person, plate)
            self.act(self.officer, "report", plate=plate, category=cat.pk)
            self.act(self.admin, "resolve", id=Violation.objects.get(plate=plate).pk, decision="confirm")
        data = s.dashboard(self.student)
        self.assertEqual(data["vehicles"].get().plate, "AAA")
        self.assertEqual(data["fines"].get().violation.plate, "AAA")

    def test_AT17_add_category(self):
        self.act(self.admin, "add_category", code="new", amount="12.50")
        for code, amount in [("NEW", "20"), ("BAD", "-1")]:
            with self.assertRaises(s.RuleError):
                self.act(self.admin, "add_category", code=code, amount=amount)
        self.assertEqual(ViolationCategory.objects.get().code, "NEW")
        self.client.force_login(self.admin)
        self.assertContains(self.client.get("/"), "Add category")


class AccountRegistration(Fixtures, TestCase):
    password = "Roadside!Lake-582"

    def submit(self, role="student", **extra):
        fields = dict(first_name="Demo", last_name="Applicant", username="newuser",
                      role=role, password1=self.password, password2=self.password)
        fields.update(extra)
        return self.client.post("/register/", fields)

    def decide(self, account, decision):
        return self.client.post("/action/", dict(action="review_account", id=account.pk,
                                                 role="admin", decision=decision))

    def approved_flow(self, role):
        response = self.submit(role, is_active="on", is_staff="on", is_superuser="on")
        self.assertRedirects(response, "/login/")
        account = User.objects.get(username="newuser")
        self.assertTrue(account.signup_pending)
        self.assertFalse(account.is_active or account.is_staff or account.is_superuser)
        self.assertTrue(account.check_password(self.password))
        credentials = dict(username=account.username, password=self.password)
        self.assertFalse(self.client.login(**credentials))
        self.client.force_login(self.admin)
        self.assertContains(self.client.get("/"), "Demo Applicant")
        self.assertRedirects(self.decide(account, "approve"), "/")
        account.refresh_from_db()
        self.assertEqual((account.signup_pending, account.is_active, account.role), (False, True, role))
        self.assertFalse(account.is_superuser or account.is_staff)
        self.assertEqual(list(AuditRecord.objects.filter(owner=account).order_by("pk")
                              .values_list("result", flat=True)), ["Pending", "Approved"])
        self.client.logout()
        self.assertRedirects(self.client.post("/login/", credentials), "/")
        self.assertEqual(self.client.get("/gate/").status_code, 200 if role == "security" else 403)
        self.assertContains(self.client.get("/"), "Sponsor visitor", count=1 if role == "staff" else 0)

    def test_student_approval(self):
        self.approved_flow("student")

    def test_staff_approval(self):
        self.approved_flow("staff")

    def test_security_approval(self):
        self.approved_flow("security")

    def test_forbidden_roles_and_invalid_passwords(self):
        self.assertContains(self.client.get("/login/"), "/register/")
        self.assertContains(self.client.get("/register/"), "Gate security officer")
        for role in ("admin", "officer", "unknown"):
            self.assertEqual(self.submit(role).status_code, 200)
        self.assertEqual(self.submit(password2="different").status_code, 200)
        self.assertEqual(self.submit(password1="123", password2="123").status_code, 200)
        self.assertFalse(User.objects.filter(username="newuser").exists())

    def test_only_admin_can_review_and_rejection_is_final(self):
        self.submit("security")
        account = User.objects.get(username="newuser")
        for person in (self.student, self.staff, self.security, self.officer):
            self.client.force_login(person)
            self.assertNotContains(self.client.get("/"), "Demo Applicant")
            self.assertEqual(self.decide(account, "approve").status_code, 403)
        self.client.force_login(self.admin)
        self.decide(account, "reject")
        self.decide(account, "approve")
        account.refresh_from_db()
        self.assertFalse(account.is_active or account.signup_pending)
        self.assertNotContains(self.client.get("/"), "Demo Applicant")
        self.assertTrue(AuditRecord.objects.filter(actor=self.admin, owner=account, result="Rejected").exists())

    def test_duplicates_and_suspended_accounts(self):
        self.submit()
        self.assertEqual(self.submit(username="NewUser").status_code, 200)
        self.assertEqual(User.objects.filter(username__iexact="newuser").count(), 1)
        self.student.is_active = False
        self.student.save()
        self.client.force_login(self.admin)
        self.decide(self.student, "approve")
        self.student.refresh_from_db()
        self.assertFalse(self.student.is_active)
        self.assertRedirects(self.client.get("/register/"), "/")
