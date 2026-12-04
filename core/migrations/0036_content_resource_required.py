import django.db.models.deletion
from django.db import migrations, models

from core.youtube_utils import parse_youtube_video_id


def give_contents_a_resource(apps, schema_editor):
    Content = apps.get_model("core", "Content")
    Resource = apps.get_model("core", "Resource")
    for content in Content.objects.filter(resource__isnull=True).select_related(
        "resource_file", "playlist__owner"
    ):
        video_id = parse_youtube_video_id(content.url)
        if content.resource_file_id:
            content.resource_id = content.resource_file.resource_id
        elif video_id:
            content.resource, _ = Resource.objects.get_or_create(
                imdb_id=f"YT{video_id}",
                defaults={
                    "name": "Untitled",
                    "name_disambiguator": f"YouTube {video_id}",
                    "media_type": "www",
                    "requester_username": content.playlist.owner.username,
                },
            )
        else:
            content.delete()
            continue
        content.save(update_fields=["resource"])


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0035_rename_annotationset_to_overlay"),
    ]

    operations = [
        migrations.RunPython(give_contents_a_resource, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="content",
            name="resource",
            field=models.ForeignKey(
                blank=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="contents",
                to="core.resource",
            ),
        ),
    ]
