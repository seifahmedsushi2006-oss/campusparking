from uuid import uuid4

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from . import services


@login_required
def dashboard(request):
    return render(request, "parking/dashboard.html", services.dashboard(request.user))


@login_required
@require_POST
def action(request):
    try:
        services.perform(request.user, request.POST)
        messages.success(request, "Changes saved.")
    except services.RuleError as exc:
        messages.error(request, str(exc))
    except (DatabaseError, ValueError):
        messages.error(request, "Could not save. Check your input and try again.")
    return redirect("dashboard")


@login_required
def simulator(request):
    if request.method == "POST":
        fields = ("key", "event_id", "direction", "plate", "zone")
        result = services.gate(request.user, *(request.POST.get(k, "") for k in fields))
        messages.info(request, " · ".join(result))
        return redirect("gate")
    context = services.gate_context(request.user)
    context["event_id"] = uuid4().hex
    return render(request, "parking/gate_simulator.html", context)
