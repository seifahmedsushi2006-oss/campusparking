"""All application decisions live here. Callers supply an authenticated user."""
from datetime import timedelta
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


def audit(actor, detail, owner=None, gate=None):
    AuditRecord.objects.create(actor=actor, owner=owner, gate=gate, detail=detail)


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
    audit(user, f"Registered {plate}", user)


def archive(user, data):
    authorize(user, "student", "staff")
    car = vehicles().get(pk=data["id"], owner=user)
    require(not stays().filter(plate=car.plate).exists(), "Close the stay first.")
    require(not live_permits().filter(vehicle=car).exists(), "Permit pending or active.")
    car.status = "Archived"
    car.save()
    audit(user, f"Archived {car.plate}", user)


def apply(user, data):
    authorize(user, "student", "staff")
    car = Vehicle.objects.get(pk=data["id"], owner=user, status="Verified")
    require(not live_permits().filter(vehicle__owner=user).exists(), "Permit pending or active.")
    zone = Zone.objects.get(pk=data["zone"])
    Permit.objects.create(vehicle=car, zone=zone)
    audit(user, f"Requested permit for {car.plate} in {zone}", user)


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
    audit(user, f"Sponsored {plate} in {zone}", user)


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
    item.save()
    audit(user, f"{model.__name__} #{item.pk} · {plate} · {item.status} {item.reason}", owner)


def change_zone(user, data):
    authorize(user, "admin")
    zone = Zone.objects.select_for_update().get(pk=data["id"])
    capacity = int(data["capacity"])
    require(zone.occupied <= capacity <= 2147483647, "Invalid capacity or below occupancy.")
    before = (zone.capacity, zone.is_open)
    zone.capacity = capacity
    zone.is_open = data.get("open") == "on"
    zone.save()
    audit(user, f"{zone} capacity/open {before} → {(capacity, zone.is_open)}")


def correct(user, data):
    """Reconcile the counter with recorded stays without inventing gate movements."""
    authorize(user, "admin")
    zone = Zone.objects.select_for_update().get(pk=data["id"])
    reason = data["reason"].strip()
    require(0 < len(reason) <= 200, "Give a correction reason.")
    count = stays().filter(zone=zone).count()
    require(count <= zone.capacity, "Raise capacity first.")
    audit(user, f"Reconciled {zone} from {zone.occupied} to {count} · {reason}")
    zone.occupied = count
    zone.save()


def catalog(user, data):
    authorize(user, "admin")
    category = ViolationCategory.objects.get(pk=data["id"])
    category.amount = Decimal(data["amount"])
    category.active = data.get("active") == "on"
    category.full_clean()
    require(category.amount >= 0, "Negative fine.")
    category.save()
    audit(user, f"{category.code} · EGP {category.amount} · active {category.active}")


def report(user, data):
    authorize(user, "officer")
    plate = normalize(data["plate"])
    category = ViolationCategory.objects.get(pk=data["category"], active=True)
    stay = stays().filter(plate=plate).first()
    car = vehicles().filter(plate=plate).first()
    owner = stay.owner if stay else (car.owner if car else None)
    Violation.objects.create(plate=plate, category=category, officer=user, owner=owner)
    audit(user, f"Reported {plate} · {category.code}", owner)


def resolve(user, data):
    authorize(user, "admin")
    case = Violation.objects.select_for_update().get(pk=data["id"], status="Reported")
    require(data["decision"] in ("confirm", "dismiss"), "Unknown decision.")
    case.status = "Dismissed"
    if data["decision"] == "confirm":
        Fine.objects.create(violation=case, amount=case.category.amount)
        case.status = "Confirmed"
    case.save()
    audit(user, f"{case.status} violation #{case.pk} · {case.plate}", case.owner)


def pay(user, data):
    authorize(user, "admin")
    fine = Fine.objects.select_for_update().get(pk=data["id"], status="Unpaid")
    ref = data["reference"].strip()
    require(0 < len(ref) <= 80 and not Fine.objects.filter(reference=ref).exists(),
            "A unique external payment reference is required.")
    fine.status, fine.reference = "Paid", ref
    fine.save(update_fields=["status", "reference"])
    audit(user, f"Paid fine #{fine.pk} · {ref}", fine.violation.owner)


ACTIONS = {fn.__name__: fn for fn in (register, archive, apply, visitor, review,
                                      change_zone, correct, catalog, report, resolve, pay)}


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
            audit(user, f"{direction} · {plate} · {zone} · {decision} · {reason} · {event_id}", owner, event)
            return decision, reason
    except (DatabaseError, ObjectDoesNotExist, KeyError, ValueError, OverflowError):
        return "Deny", "Invalid request or unavailable gate"


def gate_context(user):
    authorize(user, "security", "admin")
    return {"zones": zones(), "events": GateEvent.objects.order_by("-pk")[:15]}


def zones():
    return Zone.objects.annotate(available=F("capacity") - F("occupied")).order_by("name")


def dashboard(user):
    authorize(user, *dict(User.ROLES))
    expire()
    context = {"zones": zones()}
    logs = AuditRecord.objects.select_related("actor").order_by("-pk")
    cases = Violation.objects.select_related("category").order_by("-pk")
    fines = Fine.objects.select_related("violation").order_by("-pk")
    if user.role == "admin":
        context.update(vehicles=Vehicle.objects.select_related("owner").order_by("-pk"),
                       permits=Permit.objects.select_related("vehicle__owner", "zone").order_by("-pk"),
                       visits=VisitorPass.objects.select_related("sponsor", "zone").order_by("-pk"),
                       categories=ViolationCategory.objects.all(), cases=cases, fines=fines, logs=logs)
    elif user.role in ("student", "staff"):
        context.update(vehicles=Vehicle.objects.filter(owner=user),
                       permits=Permit.objects.filter(vehicle__owner=user).order_by("-pk"),
                       cases=cases.filter(owner=user), fines=fines.filter(violation__owner=user),
                       logs=logs.filter(owner=user))
        if user.role == "staff":
            context["visits"] = VisitorPass.objects.filter(sponsor=user)
    elif user.role == "security":
        context["logs"] = logs.filter(gate__isnull=False)
    else:
        context.update(categories=ViolationCategory.objects.filter(active=True),
                       cases=cases.filter(officer=user))
    return context
