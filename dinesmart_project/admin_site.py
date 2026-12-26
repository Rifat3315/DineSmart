"""
The admin panel (/admin/): login with email, and only for admins.

Staff  = "Staff status" ticked, no permissions  -> only the staff dashboard
Admin  = "Superuser status" ticked              -> everything
"""
from django import forms
from django.contrib.admin import AdminSite
from django.contrib.admin.forms import AdminAuthenticationForm


def is_admin(user):
    """Superusers, and staff who were given admin permissions by a superuser."""
    return user.is_active and user.is_staff and (
        user.is_superuser or bool(user.get_all_permissions())
    )


class EmailAdminLoginForm(AdminAuthenticationForm):
    username = forms.CharField(
        label="Email",
        max_length=254,
        widget=forms.TextInput(attrs={
            "autofocus": True, "inputmode": "email", "autocomplete": "username",
        }),
    )

    def clean(self):
        # Imported here, because this file loads before the User model is ready
        from core.accounts import LoginLocked, authenticate_by_email

        email = self.cleaned_data.get("username")
        password = self.cleaned_data.get("password")
        if email and password:
            try:
                user = authenticate_by_email(self.request, email, password, staff_only=True)
            except LoginLocked as locked:
                raise forms.ValidationError(str(locked))
            if user is None:
                raise forms.ValidationError("Wrong email or password.")
            if not is_admin(user):
                raise forms.ValidationError(
                    "This is a staff account. Please use Staff Login instead."
                )
            self.user_cache = user
        return self.cleaned_data


class DineSmartAdminSite(AdminSite):
    login_form = EmailAdminLoginForm

    def has_permission(self, request):
        return is_admin(request.user)
