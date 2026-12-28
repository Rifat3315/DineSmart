from django.db import migrations, models


def give_every_dish_50(apps, schema_editor):
    """Dishes that had no stock number (unlimited) start with 50 portions."""
    apps.get_model("core", "MenuItem").objects.filter(stock__isnull=True).update(stock=50)


class Migration(migrations.Migration):

    dependencies = [("core", "0021_eventpackage_is_popular")]

    operations = [
        migrations.AlterField(
            model_name="menuitem",
            name="stock",
            field=models.PositiveIntegerField(
                blank=True,
                default=50,
                help_text="Portions left. Leave empty for unlimited, 0 = sold out.",
                null=True,
            ),
        ),
        migrations.RunPython(give_every_dish_50, migrations.RunPython.noop),
    ]
