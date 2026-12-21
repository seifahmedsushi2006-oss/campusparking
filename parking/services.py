"""Parking rules, account requests and administrative decisions."""
from datetime import timedelta
from uuid import uuid4
import re
from decimal import Decimal, InvalidOperation
from secrets import compare_digest

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.db.models import F
from django.utils import timezone

from .models import (AuditRecord, Fine, GateEvent, ParkingStay, Permit, User,
                     Vehicle, Violation, ViolationCategory, VisitorPass, Zone)


class RuleError(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise RuleError(message)


def authorize(user, *roles):
    if not user.is_active or user.role not in roles or not User.objects.filter(
            pk=user.pk, role=user.role, is_active=True).exists():
        raise PermissionDenied


def normalize(value):
    plate = value.strip().replace(" ", "").replace("-", "").upper()
    require(0 < len(plate) <= 24, "Enter a plate of up to 24 characters.")
    return plate


def audit(actor, action, detail, owner=None, gate=None, result="Success"):
    AuditRecord.objects.create(
        actor=actor, owner=owner, gate=gate, detail=detail,
        source="Gate controller" if gate else "Dashboard",
        action=action, result=result,
    )


SIGNUP_ROLES = (
    ("student", "Student"),
    ("staff", "Staff"),
    ("security", "Gate security officer"),
)


@transaction.atomic
def request_account(form):
    """A validated signup is a request, not permission to use the system."""
    account = form.save(commit=False)
    require(account.role in dict(SIGNUP_ROLES), "Invalid registration role.")
    account.is_active = False
    account.signup_pending = True
    account.save()
    audit(account, "Request account", f"{account.username} requested {account.role}",
          owner=account, result="Pending")


def review_account(user, data):
    """Only the requested role can be activated, regardless of posted role fields."""
    authorize(user, "admin")
    account = pending_accounts().select_for_update().get(pk=data["id"])
    decision = data["decision"]
    require(decision in ("approve", "reject"), "Unknown account decision.")
    account.signup_pending = False
    account.is_active = decision == "approve"
    account.save(update_fields=["signup_pending", "is_active"])
    result = "Approved" if account.is_active else "Rejected"
    audit(user, "Review account", f"{account.username} ({account.role}) {result}",
          owner=account, result=result)


def pending_accounts():
    return User.objects.filter(signup_pending=True, is_active=False,
                               is_staff=False, is_superuser=False,
                               role__in=dict(SIGNUP_ROLES)).order_by("date_joined")


def expire():
    Permit.objects.filter(status="Active", ends__lte=timezone.now()).update(status="Expired")


def vehicles():
    return Vehicle.objects.exclude(status="Archived")


def stays():
    return ParkingStay.objects.filter(exited=None)


def live_permits():
    expire()
    return Permit.objects.filter(status__in=["Pending", "Active"])


# BR01–04 and BR13. Each action runs inside perform()'s transaction.
def register(user, data):
    authorize(user, "student", "staff")
    plate = normalize(data["plate"])
    require(vehicles().filter(owner=user).count() < 2, "Two vehicles already registered.")
    require(not vehicles().filter(plate=plate).exists(), "Plate already registered.")
    Vehicle.objects.create(owner=user, plate=plate)
    audit(user, "Register vehicle", f"Registered {plate}", user)


def archive(user, data):
    authorize(user, "student", "staff")
    car = vehicles().get(pk=data["id"], owner=user)
    require(not stays().filter(plate=car.plate).exists(), "Close the stay first.")
    require(not live_permits().filter(vehicle=car).exists(), "Permit pending or active.")
    car.status = "Archived"
    car.save()
    audit(user, "Archive vehicle", f"Archived {car.plate}", user)


def apply(user, data):
    authorize(user, "student", "staff")
    car = Vehicle.objects.get(pk=data["id"], owner=user, status="Verified")
    require(not live_permits().filter(vehicle__owner=user).exists(), "Permit pending or active.")
    zone = Zone.objects.get(pk=data["zone"])
    Permit.objects.create(vehicle=car, zone=zone)
    audit(user, "Apply for permit", f"Requested permit for {car.plate} in {zone}", user)


def visitor(user, data):
    authorize(user, "staff")
    plate = normalize(data["plate"])
    zone = Zone.objects.get(pk=data["zone"])
    visit = VisitorPass(sponsor=user, plate=plate, zone=zone,
                        starts=data["starts"], ends=data["ends"])
    # Form values are local Cairo times.
    from django.forms import DateTimeField
    visit.starts = DateTimeField().clean(visit.starts)
    visit.ends = DateTimeField().clean(visit.ends)
    require(timezone.now() < visit.starts < visit.ends <= visit.starts + timedelta(hours=12),
            "Choose a future visit lasting up to 12 hours.")
    overlap = VisitorPass.objects.exclude(status="Rejected").filter(
        plate=plate, starts__lt=visit.ends, ends__gt=visit.starts)
    require(not overlap.exists(), "Overlapping visit for this plate.")
    visit.save()
    audit(user, "Sponsor visitor", f"Sponsored {plate} in {zone}", user)


def review(user, data):
    authorize(user, "admin")
    model = {"vehicle": Vehicle, "permit": Permit, "visit": VisitorPass}[data["kind"]]
    pending = "Pending Verification" if model is Vehicle else "Pending"
    item = model.objects.select_for_update().get(pk=data["id"], status=pending)
    decision = data["decision"]
    require(decision in ("approve", "reject"), "Unknown decision.")
    if model is Vehicle:
        owner, plate = item.owner, item.plate
    elif model is Permit:
        owner, plate = item.vehicle.owner, item.vehicle.plate
    else:
        owner, plate = item.sponsor, item.plate

    if decision == "reject":
        item.reason = data.get("reason", "").strip()
        require(0 < len(item.reason) <= 200, "Provide a rejection reason (1–200 characters).")
        item.status = "Rejected"
    elif model is Vehicle:
        item.status = "Verified"
    elif model is Permit:
        require(owner.is_active and owner.role in ("student", "staff") and
                item.vehicle.status == "Verified", "Vehicle or account ineligible.")
        item.starts = timezone.now()
        item.ends = item.starts + timedelta(days=120)
        item.status = "Active"
    else:
        require(owner.is_active and owner.role == "staff" and item.starts > timezone.now(),
                "Visit must have an active sponsor and a future start.")
        item.status = "Approved"
        item.token = uuid4()
    item.save()
    audit(user, f"Review {model.__name__}", f"{model.__name__} #{item.pk} · {plate} · {item.status} {item.reason}", owner, result=item.status)


def change_zone(user, data):
    authorize(user, "admin")
    zone = Zone.objects.select_for_update().get(pk=data["id"])
    capacity = int(data["capacity"])
    require(zone.occupied <= capacity <= 2147483647, "Invalid capacity or below occupancy.")
    before = (zone.capacity, zone.is_open)
    zone.capacity = capacity
    zone.is_open = data.get("open") == "on"
    zone.save()
    audit(user, "Change zone", f"{zone} capacity/open {before} → {(capacity, zone.is_open)}")


def correct(user, data):
    """Reconcile the counter with recorded stays without inventing gate movements."""
    authorize(user, "admin")
    zone = Zone.objects.select_for_update().get(pk=data["id"])
    reason = data["reason"].strip()
    require(0 < len(reason) <= 200, "Give a correction reason.")
    count = stays().filter(zone=zone).count()
    require(count <= zone.capacity, "Raise capacity first.")
    audit(user, "Reconcile zone", f"Reconciled {zone} from {zone.occupied} to {count} · {reason}")
    zone.occupied = count
    zone.save()


def open_missing_stay(user, data):
    """Record an observed car without fabricating an entry from the controller."""
    authorize(user, "admin")
    zone = Zone.objects.select_for_update().get(pk=data["id"])
    plate = normalize(data["plate"])
    incident = data["incident"].strip().upper()
    reason = data["reason"].strip()
    require(0 < len(incident) <= 60 and 0 < len(reason) <= 200, "Incident and reason required.")
    require(not ParkingStay.objects.filter(incident=incident).exists(), "Incident already used.")
    require(not stays().filter(plate=plate).exists(), "Plate already parked.")
    count = stays().filter(zone=zone).count()
    require(count == zone.occupied, "Reconcile the zone first.")
    require(count < zone.capacity, "Correction would exceed capacity.")
    owner = User.objects.get(username=data["owner"].strip(), role__in=["student", "staff"])
    car = vehicles().filter(plate=plate).first()
    require(not car or car.owner_id == owner.pk, "Account does not match the vehicle.")
    stay = ParkingStay.objects.create(
        plate=plate, owner=owner, zone=zone, incident=incident, correction_reason=reason)
    zone.occupied += 1
    zone.save()
    audit(user, "Open missing stay",
          f"Stay #{stay.pk} · {plate} · zone #{zone.pk} · {incident} · {reason}", owner)


def add_category(user, data):
    authorize(user, "admin")
    code = data["code"].strip().upper()
    require(re.fullmatch(r"[A-Z0-9_]{1,40}", code), "Use letters, digits and underscores.")
    require(not ViolationCategory.objects.filter(code__iexact=code).exists(), "Duplicate code.")
    category = ViolationCategory(code=code, amount=Decimal(data["amount"]))
    category.full_clean()
    require(category.amount >= 0, "Negative fine.")
    category.save()
    audit(user, "Create category", f"{code} · EGP {category.amount}")


def catalog(user, data):
    authorize(user, "admin")
    category = ViolationCategory.objects.get(pk=data["id"])
    category.amount = Decimal(data["amount"])
    category.active = data.get("active") == "on"
    category.full_clean()
    require(category.amount >= 0, "Negative fine.")
    category.save()
    audit(user, "Update category", f"{category.code} · EGP {category.amount} · active {category.active}")


def report(user, data):
    authorize(user, "officer")
    plate = normalize(data["plate"])
    category = ViolationCategory.objects.get(pk=data["category"], active=True)
    stay = stays().filter(plate=plate).first()
    car = vehicles().filter(plate=plate).first()
    owner = stay.owner if stay else (car.owner if car else None)
    Violation.objects.create(plate=plate, category=category, officer=user, owner=owner)
    audit(user, "Report violation", f"Reported {plate} · {category.code}", owner)


def resolve(user, data):
    authorize(user, "admin")
    case = Violation.objects.select_for_update().get(pk=data["id"], status="Reported")
    require(data["decision"] in ("confirm", "dismiss"), "Unknown decision.")
    case.status = "Dismissed"
    if data["decision"] == "confirm":
        Fine.objects.create(violation=case, amount=case.category.amount)
        case.status = "Confirmed"
    case.save()
    audit(user, "Resolve violation", f"{case.status} violation #{case.pk} · {case.plate}", case.owner)


def pay(user, data):
    authorize(user, "admin")
    fine = Fine.objects.select_for_update().get(pk=data["id"], status="Unpaid")
    ref = data["reference"].strip()
    require(0 < len(ref) <= 80 and not Fine.objects.filter(reference=ref).exists(),
            "A unique external payment reference is required.")
    fine.status, fine.reference = "Paid", ref
    fine.save(update_fields=["status", "reference"])
    audit(user, "Record payment", f"Paid fine #{fine.pk} · {ref}", fine.violation.owner)


ACTIONS = {fn.__name__: fn for fn in (review_account, register, archive, apply, visitor, review,
                                      change_zone, correct, open_missing_stay, add_category, catalog, report, resolve, pay)}


@transaction.atomic
def perform(user, data):
    try:
        ACTIONS[data["action"]](user, data)
    except (KeyError, ObjectDoesNotExist, InvalidOperation, ValidationError, OverflowError) as exc:
        raise RuleError("Invalid details or record no longer available.") from exc


# BR08. Authorization and allocation share the same transaction.
def enter(zone, plate, now):
    if not zone.is_open:
        return "Deny", "Zone closed", None
    if zone.occupied >= zone.capacity:
        return "Deny", "Zone full", None
    if stays().filter(plate=plate).exists():
        return "Deny", "Already parked", None
    if Vehicle.objects.filter(plate=plate, status="Archived").exists() and not vehicles().filter(plate=plate).exists():
        return "Deny", "Archived plate", None

    permit = Permit.objects.filter(vehicle__plate=plate, vehicle__status="Verified",
        vehicle__owner__is_active=True, zone=zone, status="Active", starts__lte=now, ends__gt=now).first()
    if permit:
        owner, reason = permit.vehicle.owner, "Valid permit"
    else:
        visit = VisitorPass.objects.select_for_update().filter(plate=plate, zone=zone,
            sponsor__is_active=True, status="Approved", starts__lte=now, ends__gt=now).first()
        if not visit:
            return "Deny", "No valid permit or visit", None
        visit.status = "Used"
        visit.save()
        owner, reason = visit.sponsor, "Visitor admitted"

    ParkingStay.objects.create(plate=plate, owner=owner, zone=zone, entered=now)
    zone.occupied += 1
    zone.save()
    return "Allow", reason, owner


# BR09. An exit needs only an open stay, even in a closed zone.
def exit_zone(zone, plate, now):
    stay = stays().select_for_update().filter(plate=plate, zone=zone).first()
    if not stay or zone.occupied == 0:
        return "Review Required", "Stay or count mismatch", None
    stay.exited = now
    stay.save()
    zone.occupied -= 1
    zone.save()
    return "Allow", "Stay closed", stay.owner


def gate(user, key, event_id, direction, plate, zone_id):
    authorize(user, "security", "admin")
    if not key or not compare_digest(key.encode(), settings.GATE_KEY.encode()):
        return "Deny", "Controller authentication failed"
    try:
        with transaction.atomic():
            event_id = event_id.strip()
            require(0 < len(event_id) <= 64, "Invalid event ID.")
            prior = GateEvent.objects.filter(event_id=event_id).first()
            if prior:
                return prior.decision, prior.reason
            plate = normalize(plate)
            zone = Zone.objects.select_for_update().get(pk=zone_id)
            expire()
            workflow = {"Entry": enter, "Exit": exit_zone}[direction]
            decision, reason, owner = workflow(zone, plate, timezone.now())
            event = GateEvent.objects.create(event_id=event_id, direction=direction,
                plate=plate, zone=zone, decision=decision, reason=reason)
            audit(user, direction, f"{direction} · {plate} · {zone} · {decision} · {reason} · {event_id}", owner, event, decision)
            return decision, reason
    except (DatabaseError, ObjectDoesNotExist, KeyError, ValueError, OverflowError):
        return "Deny", "Invalid request or unavailable gate"


def gate_context(user):
    authorize(user, "security", "admin")
    return {"zones": zones(), "events": GateEvent.objects.order_by("-pk")[:15]}


def zones():
    return Zone.objects.annotate(available=F("capacity") - F("occupied")).order_by("name")


class AuditPolicy:
    """Deny by default. Subclasses select only the records their role may read."""
    def visible(self, records):
        return records.none()


class AdminAudit(AuditPolicy):
    def visible(self, records):
        return records


class SecurityAudit(AuditPolicy):
    def visible(self, records):
        return records.filter(gate__isnull=False)


AUDIT_POLICIES = {"admin": AdminAudit(), "security": SecurityAudit()}


def audit_history(user, policies=AUDIT_POLICIES):
    authorize(user, "admin", "security")
    records = AuditRecord.objects.select_related("actor").order_by("-pk")
    return policies.get(user.role, AuditPolicy()).visible(records)


def dashboard(user):
    authorize(user, *dict(User.ROLES))
    expire()
    context = {"zones": zones()}
    cases = Violation.objects.select_related("category").order_by("-pk")
    fines = Fine.objects.select_related("violation").order_by("-pk")
    if user.role == "admin":
        context.update(accounts=pending_accounts(),
                       vehicles=Vehicle.objects.select_related("owner").order_by("-pk"),
                       permits=Permit.objects.select_related("vehicle__owner", "zone").order_by("-pk"),
                       visits=VisitorPass.objects.select_related("sponsor", "zone").order_by("-pk"),
                       categories=ViolationCategory.objects.all(), cases=cases, fines=fines, logs=audit_history(user))
    elif user.role in ("student", "staff"):
        context.update(vehicles=Vehicle.objects.filter(owner=user),
                       permits=Permit.objects.filter(vehicle__owner=user).order_by("-pk"),
                       cases=cases.filter(owner=user), fines=fines.filter(violation__owner=user))
        if user.role == "staff":
            context["visits"] = VisitorPass.objects.filter(sponsor=user)
    elif user.role == "security":
        context["logs"] = audit_history(user)
    else:
        context.update(categories=ViolationCategory.objects.filter(active=True),
                       cases=cases.filter(officer=user))
    return context
