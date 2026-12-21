from django.contrib.auth.models import AbstractUser, UserManager
from django.db import models
from django.db.models import F, Q
from django.utils import timezone


class User(AbstractUser):
    ROLES = [(r, r.title()) for r in ("student", "staff", "admin", "officer", "security")]
    # Inactive accounts may also be suspended. Only new applications enter review.
    signup_pending = models.BooleanField(default=False)
    role = models.CharField(max_length=10, choices=ROLES, blank=True)


class RoleManager(UserManager):
    def get_queryset(self):
        return super().get_queryset().filter(role=self.model.ROLE)


class RoleMixin:
    def save(self, *args, **kwargs):
        self.role = self.ROLE
        super().save(*args, **kwargs)


class Student(RoleMixin, User):
    ROLE = "student"
    objects = RoleManager()

    class Meta:
        proxy = True


class Staff(RoleMixin, User):
    ROLE = "staff"
    objects = RoleManager()

    class Meta:
        proxy = True


class ParkingAdmin(RoleMixin, User):
    ROLE = "admin"
    objects = RoleManager()

    class Meta:
        proxy = True


class ParkingOfficer(RoleMixin, User):
    ROLE = "officer"
    objects = RoleManager()

    class Meta:
        proxy = True


class GateSecurityOfficer(RoleMixin, User):
    ROLE = "security"
    objects = RoleManager()

    class Meta:
        proxy = True


class Zone(models.Model):
    updated = models.DateTimeField(auto_now=True)
    name = models.CharField(max_length=80, unique=True)
    capacity = models.PositiveIntegerField()
    occupied = models.PositiveIntegerField(default=0)
    is_open = models.BooleanField(default=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(occupied__lte=F("capacity")), name="zone_bounds")]

    def __str__(self):
        return self.name


class PlateRecord(models.Model):
    plate = models.CharField(max_length=24)

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        from .services import normalize
        self.plate = normalize(self.plate)
        super().save(*args, **kwargs)


class Vehicle(PlateRecord):
    owner = models.ForeignKey(User, on_delete=models.PROTECT)
    status = models.CharField(max_length=24, default="Pending Verification")
    reason = models.CharField(max_length=200, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["plate"], condition=~Q(status="Archived"),
                                               name="current_plate")]


class Permit(models.Model):
    vehicle = models.ForeignKey(Vehicle, on_delete=models.PROTECT)
    zone = models.ForeignKey(Zone, on_delete=models.PROTECT)
    status = models.CharField(max_length=12, default="Pending")
    starts = models.DateTimeField(null=True)
    ends = models.DateTimeField(null=True)
    reason = models.CharField(max_length=200, blank=True)


class VisitorPass(PlateRecord):
    token = models.UUIDField(unique=True, null=True, editable=False)
    sponsor = models.ForeignKey(User, on_delete=models.PROTECT)
    zone = models.ForeignKey(Zone, on_delete=models.PROTECT)
    starts = models.DateTimeField()
    ends = models.DateTimeField()
    status = models.CharField(max_length=12, default="Pending")
    reason = models.CharField(max_length=200, blank=True)


class ParkingStay(PlateRecord):
    incident = models.CharField(max_length=60, null=True, unique=True)
    correction_reason = models.CharField(max_length=200, blank=True)
    zone = models.ForeignKey(Zone, on_delete=models.PROTECT)
    owner = models.ForeignKey(User, on_delete=models.PROTECT)
    entered = models.DateTimeField(default=timezone.now)
    exited = models.DateTimeField(null=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["plate"], condition=Q(exited=None),
                                               name="one_open_stay")]


class GateEvent(PlateRecord):
    event_id = models.CharField(max_length=64, unique=True)
    direction = models.CharField(max_length=5)
    zone = models.ForeignKey(Zone, on_delete=models.PROTECT)
    decision = models.CharField(max_length=20)
    reason = models.CharField(max_length=120)
    created = models.DateTimeField(auto_now_add=True)


class ViolationCategory(models.Model):
    code = models.CharField(max_length=40, unique=True)
    amount = models.DecimalField(max_digits=9, decimal_places=2)
    active = models.BooleanField(default=True)


class Violation(PlateRecord):
    officer = models.ForeignKey(User, on_delete=models.PROTECT)
    owner = models.ForeignKey(User, null=True, on_delete=models.PROTECT, related_name="citations")
    category = models.ForeignKey(ViolationCategory, on_delete=models.PROTECT)
    status = models.CharField(max_length=12, default="Reported")
    created = models.DateTimeField(auto_now_add=True)


class Fine(models.Model):
    violation = models.OneToOneField(Violation, on_delete=models.PROTECT)
    amount = models.DecimalField(max_digits=9, decimal_places=2, editable=False)
    status = models.CharField(max_length=10, default="Unpaid")
    reference = models.CharField(max_length=80, null=True, unique=True)


class AuditRecord(models.Model):
    source = models.CharField(max_length=30, default="Legacy")
    action = models.CharField(max_length=50, default="Historical record")
    result = models.CharField(max_length=30, default="See details")
    actor = models.ForeignKey(User, on_delete=models.PROTECT)
    owner = models.ForeignKey(User, null=True, related_name="history", on_delete=models.PROTECT)
    gate = models.OneToOneField(GateEvent, null=True, on_delete=models.PROTECT)
    detail = models.CharField(max_length=400)
    created = models.DateTimeField(auto_now_add=True)
