from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


def release_cancelled_slots(apps, schema_editor):
    """Old cancelled bookings must stop blocking their slot too."""
    Reservation = apps.get_model("core", "Reservation")
    Reservation.objects.filter(status="cancelled").update(active_slot=None)


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("core", "0008_alter_order_payment_status"),
    ]

    operations = [
        migrations.CreateModel(
            name="CustomerProfile",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("phone", models.CharField(max_length=20)),
                ("user", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="customer_profile", to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.AddField(
            model_name="reservation",
            name="active_slot",
            field=models.BooleanField(default=True, editable=False, null=True),
        ),
        migrations.RunPython(release_cancelled_slots, migrations.RunPython.noop),
        # Add the new constraint BEFORE dropping the old one: MySQL needs an
        # index that starts with table_id for the foreign key at all times.
        migrations.AddConstraint(
            model_name="reservation",
            constraint=models.UniqueConstraint(
                fields=("table", "date", "slot_start", "active_slot"),
                name="unique_active_table_slot",
            ),
        ),
        migrations.AlterUniqueTogether(
            name="reservation",
            unique_together=set(),
        ),
    ]
