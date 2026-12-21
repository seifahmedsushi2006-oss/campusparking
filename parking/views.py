from uuid import uuid4

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError, IntegrityError
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from . import services
from .forms import SignupForm


def signup(request):
    if request.user.is_authenticated:
        return redirect("dashboard")
    form = SignupForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            services.request_account(form)
        except IntegrityError:
            form.add_error(None, "Could not create this account. Check the username and try again.")
        else:
            messages.success(request, "Request submitted. Sign in after the parking administrator approves your account.")
            return redirect("login")
    return render(request, "parking/signup.html", {"form": form})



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
