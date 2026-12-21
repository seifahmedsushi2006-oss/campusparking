from django import forms
from django.contrib.auth.forms import UserCreationForm

from .models import User
from .services import SIGNUP_ROLES


class SignupForm(UserCreationForm):
    """Use Django's username checks, password confirmation and password validators."""

    role = forms.ChoiceField(label="Requested role", choices=SIGNUP_ROLES)
    first_name = forms.CharField(max_length=150)
    last_name = forms.CharField(max_length=150)

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("first_name", "last_name", "username", "role")
