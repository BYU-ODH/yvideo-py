import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0034_subtitle_sharing"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="annotationset",
            name="unique_annotation_set_name_per_resource_owner",
        ),
        migrations.RemoveConstraint(
            model_name="track",
            name="unique_track_name_per_annotation_set",
        ),
        migrations.RenameModel(old_name="AnnotationSet", new_name="Overlay"),
        migrations.RenameField(
            model_name="content", old_name="annotation_set", new_name="overlay"
        ),
        migrations.RenameField(
            model_name="track", old_name="annotation_set", new_name="overlay"
        ),
        migrations.AlterField(
            model_name="overlay",
            name="resource",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="overlays",
                to="core.resource",
            ),
        ),
        migrations.AlterField(
            model_name="overlay",
            name="owner",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="owned_overlays",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddConstraint(
            model_name="overlay",
            constraint=models.UniqueConstraint(
                fields=("name", "resource", "owner"),
                name="unique_overlay_name_per_resource_owner",
            ),
        ),
        migrations.AddConstraint(
            model_name="track",
            constraint=models.UniqueConstraint(
                fields=("overlay", "name"),
                name="unique_track_name_per_overlay",
            ),
        ),
        *[
            migrations.AlterField(
                model_name=f"{kind}annotation",
                name="description",
                field=models.TextField(
                    blank=True,
                    help_text="Short description of what content this item covers.",
                ),
            )
            for kind in ("blank", "blur", "comment", "mute", "pause", "skip")
        ],
        *[
            migrations.AlterModelOptions(
                name=f"{kind}annotation",
                options={"verbose_name": f"{kind} item"},
            )
            for kind in ("blank", "blur", "comment", "mute", "pause", "skip")
        ],
        migrations.AlterField(
            model_name="bluranchorpoint",
            name="blur_annotation",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="blur_anchor_points",
                to="core.blurannotation",
                verbose_name="blur item",
            ),
        ),
    ]
