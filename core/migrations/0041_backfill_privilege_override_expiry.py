from django.db import migrations
from django.db import models

from core.models import default_override_expiry


# Overrides saved before 0038 have no expiry date, and an undated override
# grants nothing, so imported playlist owners lost instructor access.
def backfill_override_expiry(apps, schema_editor):
    User = apps.get_model("core", "User")
    User.objects.filter(
        privilege_level_override__isnull=False,
        privilege_level_override_expires_at__isnull=True,
    ).update(privilege_level_override_expires_at=default_override_expiry())


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0040_resourcefile_waveform_peaks"),
    ]

    operations = [
        migrations.AlterField(
            model_name="user",
            name="privilege_level_override_expires_at",
            field=models.DateTimeField(
                blank=True,
                help_text="If an override is set and this is left blank, it expires 4 months from now.",
                null=True,
            ),
        ),
        migrations.RunPython(backfill_override_expiry, migrations.RunPython.noop),
    ]
