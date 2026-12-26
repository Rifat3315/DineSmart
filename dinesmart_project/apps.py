from django.contrib.admin.apps import AdminConfig


class DineSmartAdminConfig(AdminConfig):
    """Makes Django use our own admin site (see admin_site.py)."""
    default_site = 'dinesmart_project.admin_site.DineSmartAdminSite'
