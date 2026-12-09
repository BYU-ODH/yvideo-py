from collections import Counter

from django.core.management.base import BaseCommand

from core.models import Resource
from core.models import ResourceFile


class Command(BaseCommand):
    help = (
        "Compute waveforms for audio files that have none: files ffmpeg failed on "
        "earlier, or files added before waveforms existed."
    )

    def handle(self, *args, **options):
        missing = (
            ResourceFile.objects.filter(
                resource__media_type=Resource.MediaType.AUDIO,
                waveform_peaks__isnull=True,
            )
            .exclude(file="")
            .order_by("pk")
        )
        counts = Counter()
        for resource_file in missing.iterator():
            if resource_file.update_waveform_peaks():
                counts["computed"] += 1
            else:
                counts["failed"] += 1
                self.stderr.write(
                    self.style.WARNING(f"ResourceFile {resource_file.pk}: failed")
                )
        self.stdout.write(
            f"Summary: {counts['computed']} computed, {counts['failed']} failed."
        )
