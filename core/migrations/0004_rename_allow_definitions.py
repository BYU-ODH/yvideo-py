from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0003_remove_pauseannotation_message"),
    ]

    operations = [
        migrations.RenameField(
            model_name="content",
            old_name="allow_definitions",
            new_name="allow_translations",
        ),
    ]
