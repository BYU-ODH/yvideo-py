from django.db import migrations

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
        migrations.RunPython(backfill_override_expiry, migrations.RunPython.noop),
    ]
