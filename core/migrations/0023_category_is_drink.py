import re

from django.db import migrations, models

DRINK_WORDS = re.compile(
    r"\b(drinks?|beverages?|coffees?|teas?|juices?|mojos?|mojitos?|mocktails?|"
    r"shakes?|lassis?|sodas?|smoothies?|lemonades?)\b",
    re.IGNORECASE,
)


def looks_like_drinks(name):
    return bool(DRINK_WORDS.search(name.replace("-", " ")))


def mark_drinks(apps, schema_editor):
    """Categories named like drinks (Drinks, Coffee, Juice ...) get the tick,
    and their dishes still on the starting 50 stop being counted."""
    Category = apps.get_model("core", "Category")
    MenuItem = apps.get_model("core", "MenuItem")
    for category in Category.objects.all():
        if looks_like_drinks(category.name) or looks_like_drinks(category.slug):
            category.is_drink = True
            category.save(update_fields=["is_drink"])
            MenuItem.objects.filter(category=category, stock=50).update(stock=None)


class Migration(migrations.Migration):

    dependencies = [("core", "0022_default_stock")]

    operations = [
        migrations.AddField(
            model_name="category",
            name="is_drink",
            field=models.BooleanField(
                default=False,
                help_text="Ticked: new dishes here start with unlimited stock. The admin can still type a number.",
                verbose_name="drinks",
            ),
        ),
        migrations.RunPython(mark_drinks, migrations.RunPython.noop),
    ]
