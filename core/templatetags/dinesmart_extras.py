from django import template
from django.conf import settings
from django.contrib.staticfiles import finders
from django.templatetags.static import static

register = template.Library()


@register.filter
def get_item(dictionary, key):
    """Look up a dict value by a variable key inside a template: {{ mydict|get_item:key }}"""
    if not dictionary:
        return None
    return dictionary.get(key)


@register.simple_tag
def local_or_online(path):
    """Our own copy from static/ if it was downloaded (works offline), otherwise the online link."""
    if finders.find(path):
        return static(path)
    return settings.ONLINE_FILES[path]
