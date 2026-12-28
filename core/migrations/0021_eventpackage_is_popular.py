from django.db import migrations, models


def mark_standard(apps, schema_editor):
    apps.get_model("core", "EventPackage").objects.filter(name="Standard").update(is_popular=True)


class Migration(migrations.Migration):

    dependencies = [("core", "0020_event_packages")]

    operations = [
        migrations.AddField(
            model_name="eventpackage",
            name="is_popular",
            field=models.BooleanField(
                default=False, help_text="Marked as most popular in the event form.", verbose_name="most popular"
            ),
        ),
        migrations.RunPython(mark_standard, migrations.RunPython.noop),
    ]
