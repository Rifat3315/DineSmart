from django.db import migrations

PACKAGES = [
    ("Basic", 450, "Kacchi Biryani, Borhani, Firni"),
    ("Standard", 650, "Kacchi Biryani, Chicken Kebab, Borhani, Firni"),
    ("Premium", 900, "Kacchi Biryani, Beef Rezala, Prawn Malaikari, Seekh Kebab, Borhani, Firni"),
]


def add_packages(apps, schema_editor):
    """The first three packages. The admin can change them later."""
    EventPackage = apps.get_model("core", "EventPackage")
    if not EventPackage.objects.exists():
        for order, (name, price, includes) in enumerate(PACKAGES):
            EventPackage.objects.create(
                name=name, price_per_person=price, includes=includes, display_order=order
            )


class Migration(migrations.Migration):

    dependencies = [("core", "0019_stock_packages_advance")]

    operations = [migrations.RunPython(add_packages, migrations.RunPython.noop)]
