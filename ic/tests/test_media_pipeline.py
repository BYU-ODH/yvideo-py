"""Upload → ingest → SD transcode → release, with real ffmpeg where it matters."""

from datetime import timedelta
import json
from pathlib import Path
import unittest
from unittest import mock

from django.test import TestCase
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format

from core.factories import ContentFactory
from core.factories import PlaylistFactory
from core.factories import ResourceFactory
from core.models import Content
from core.models import Language
from core.models import ResourceAccess
from core.models import ResourceFile
from ic import jobs
from ic import media
from ic import readiness
from ic.models import ICBoothReport
from ic.models import ICProgram
from ic.models import ICProgramItem
from ic.models import ICUpload
from ic.models import ICVideo
from ic.models import MediaJob
from ic.testing import FFMPEG_AVAILABLE
from ic.testing import ICTempDirsMixin
from ic.testing import make_ic_editor
from ic.testing import make_master
from ic.testing import make_mp4
from ic.testing import make_sd_file
from ic.testing import make_video_item


@unittest.skipUnless(FFMPEG_AVAILABLE, "needs ffmpeg and ffprobe")
class MediaHelperTests(ICTempDirsMixin, TestCase):
    def test_timeline_mismatch_is_rejected(self):
        long = media.probe(make_mp4(self._ic_tmp / "long.mp4", seconds=3))
        short = media.probe(make_mp4(self._ic_tmp / "short.mp4", seconds=2))
        with self.assertRaises(media.MediaError):
            media.assert_same_timeline(long, short)


def run_due_jobs():
    while (job := jobs.claim_next()) is not None:
        jobs.run(job)


class UploadFlowTests(ICTempDirsMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.editor = make_ic_editor()
        self.resource = ResourceFactory(name="Amélie")
        self.playlist = PlaylistFactory(owner=self.editor, is_ic=True)
        self.client.force_login(self.editor)

    def start(self, size, filename="amelie.mp4", **form):
        form = {
            "playlist": self.playlist.pk,
            "acknowledged_compliance": "on",
            "acknowledged_fair_use_limitation": "on",
            **form,
        }
        return self.client.post(
            reverse("ic_upload_create", args=[self.resource.pk]),
            data=json.dumps({"filename": filename, "size": size, "form": form}),
            content_type="application/json",
        )

    def put(self, upload, offset, data):
        return self.client.put(
            f"{upload['chunk_url']}?offset={offset}",
            data=data,
            content_type="application/octet-stream",
        )

    def start_video(self, size, title="Trailer", mode="once"):
        return self.client.post(
            reverse("ic_video_upload_create", args=[self.program.pk]),
            data=json.dumps(
                {
                    "filename": "trailer.mp4",
                    "size": size,
                    "form": {"title": title, "mode": mode},
                }
            ),
            content_type="application/json",
        )

    def upload_file(self, path, start=None, **form):
        data = Path(path).read_bytes()
        upload = (start or self.start)(len(data), **form).json()
        half = len(data) // 2
        self.assertEqual(self.put(upload, 0, data[:half]).status_code, 200)
        self.assertEqual(self.put(upload, half, data[half:]).status_code, 200)
        response = self.client.post(upload["finalize_url"])
        self.assertEqual(response.status_code, 200, response.content)
        return upload

    def test_resume_after_an_offset_mismatch(self):
        upload = self.start(8).json()
        self.assertEqual(self.put(upload, 0, b"1234").json()["received_bytes"], 4)
        conflict = self.put(upload, 0, b"1234")
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json()["received_bytes"], 4)
        again = self.start(8).json()
        self.assertEqual(again["id"], upload["id"])
        self.assertEqual(again["received_bytes"], 4)
        # Finalizing early, or sending more than the declared size, is refused.
        self.assertEqual(self.client.post(upload["finalize_url"]).status_code, 409)
        self.assertEqual(self.put(upload, 4, b"567890").status_code, 400)
        self.assertEqual(self.put(upload, 4, b"5678").json()["received_bytes"], 8)

    def test_someone_elses_upload_is_off_limits(self):
        upload = self.start(8).json()
        other = make_ic_editor()
        self.client.force_login(other)
        self.assertEqual(self.put(upload, 0, b"1234").status_code, 403)

    @unittest.skipUnless(FFMPEG_AVAILABLE, "needs ffmpeg and ffprobe")
    def test_ingest_and_transcode_create_master_and_sd_file(self):
        source = make_mp4(self._ic_tmp / "source.mp4", seconds=2, size="1280x720")
        upload = self.upload_file(source)
        run_due_jobs()
        upload_row = ICUpload.objects.get(pk=upload["id"])
        self.assertEqual(upload_row.status, ICUpload.Status.DONE, upload_row.error)
        master = ResourceFile.objects.get(
            resource=self.resource, is_projection_file=True
        )
        self.assertTrue(Path(master.file.path).is_relative_to(self.projection_root))
        self.assertEqual(master.probe["height"], 720)
        sd = master.derivatives.get()
        self.assertEqual(sd.probe["height"], 480)
        self.assertTrue(Path(sd.file.path).is_relative_to(self.media_root))
        self.assertFalse(sd.is_projection_file)
        self.assertEqual(
            MediaJob.objects.get(kind=MediaJob.Kind.TRANSCODE).status,
            MediaJob.Status.SUCCEEDED,
        )

        # Replacing the master moves its contents to the new SD file; the old one goes.
        content = ContentFactory(resource_file=sd, resource=self.resource)
        old_sd_path = Path(sd.file.path)
        with self.captureOnCommitCallbacks(execute=True):
            self.upload_file(make_mp4(self._ic_tmp / "better.mp4", seconds=2, rate=25))
            run_due_jobs()
        content.refresh_from_db()
        new_master = ResourceFile.objects.get(
            resource=self.resource, is_projection_file=True
        )
        self.assertEqual(content.resource_file.derived_from, new_master)
        self.assertFalse(ResourceFile.objects.filter(pk=sd.pk).exists())
        self.assertFalse(old_sd_path.exists())

    @unittest.skipUnless(FFMPEG_AVAILABLE, "needs ffmpeg and ffprobe")
    def test_reuploading_the_same_master_keeps_it_and_restores_a_released_one(self):
        source = make_mp4(self._ic_tmp / "source.mp4")
        self.upload_file(source)
        run_due_jobs()
        master = ResourceFile.objects.get(
            resource=self.resource, is_projection_file=True
        )
        second = self.upload_file(source)
        run_due_jobs()
        self.assertEqual(
            ICUpload.objects.get(pk=second["id"]).status, ICUpload.Status.DONE
        )
        self.assertEqual(self.resource.resource_files.count(), 2)

        Path(master.file.path).unlink()
        master.master_released_at = timezone.now()
        master.save()
        third = self.upload_file(source)
        run_due_jobs()
        self.assertEqual(
            ICUpload.objects.get(pk=third["id"]).status, ICUpload.Status.DONE
        )
        master.refresh_from_db()
        self.assertIsNone(master.master_released_at)
        self.assertTrue(Path(master.file.path).exists())

    @unittest.skipUnless(FFMPEG_AVAILABLE, "needs ffmpeg and ffprobe")
    def test_a_film_joins_its_playlist_once_its_sd_file_is_made(self):
        # Another film's content was renamed to this film's title.
        ContentFactory(playlist=self.playlist, title="Amélie")
        french = Language.objects.first()
        self.upload_file(
            make_mp4(self._ic_tmp / "source.mp4"), audio_language=french.pk
        )
        films = Content.objects.filter(resource=self.resource)
        jobs.run(jobs.claim_next())
        self.assertFalse(films.exists())
        listing = self.client.get(reverse("ic_manage_resources"))
        self.assertContains(listing, f"Joins {self.playlist.name}")
        run_due_jobs()
        content = films.get()
        self.assertEqual(content.playlist, self.playlist)
        self.assertEqual(content.title, "Amélie (2)")
        master = content.resource_file.derived_from
        self.assertTrue(master.is_projection_file)
        self.assertEqual(master.audio_language, french)

    @unittest.skipUnless(FFMPEG_AVAILABLE, "needs ffmpeg and ffprobe")
    def test_a_film_joins_every_playlist_chosen_before_its_sd_file_exists(self):
        others = [
            PlaylistFactory(owner=self.editor, is_ic=True, name=name)
            for name in ("Retry", "Replacement")
        ]
        source = make_mp4(self._ic_tmp / "source.mp4")
        self.upload_file(source)
        jobs.run(jobs.claim_next())
        with mock.patch.object(
            jobs.media, "transcode_sd", side_effect=jobs.media.MediaError("Disk full")
        ):
            self.assertEqual(jobs.run(jobs.claim_next()).status, "failed")
        # The same file again, then a different one before its transcode runs.
        self.upload_file(source, playlist=others[0].pk)
        jobs.run(jobs.claim_next())
        better = make_mp4(self._ic_tmp / "better.mp4", rate=25)
        self.upload_file(better, playlist=others[1].pk)
        run_due_jobs()
        self.assertEqual(
            set(
                Content.objects.filter(resource=self.resource).values_list(
                    "playlist", flat=True
                )
            ),
            {self.playlist.pk, *(p.pk for p in others)},
        )
        self.assertEqual(MediaJob.objects.filter(status="failed").count(), 1)

    def test_uploading_needs_the_acknowledgements_and_an_ic_playlist_of_ones_own(self):
        for form in (
            {"acknowledged_compliance": ""},
            {"acknowledged_fair_use_limitation": ""},
            {"playlist": ""},
            {"playlist": PlaylistFactory(is_ic=True).pk},
            {"playlist": PlaylistFactory(owner=self.editor, is_ic=False).pk},
        ):
            with self.subTest(form):
                self.assertEqual(self.start(8, **form).status_code, 400)
        self.assertFalse(self.editor.can_access_resource(self.resource))
        self.assertEqual(self.start(8).status_code, 201)
        self.assertTrue(
            ResourceAccess.objects.filter(
                user=self.editor, resource=self.resource
            ).exists()
        )

    @unittest.skipUnless(FFMPEG_AVAILABLE, "needs ffmpeg and ffprobe")
    def test_a_trailer_goes_straight_into_its_programs(self):
        today = timezone.localdate()
        source = make_mp4(self._ic_tmp / "trailer.mp4")
        items = []
        for name in ("This week", "Next week"):
            self.program = ICProgram.objects.create(
                name=name, start_date=today, end_date=today
            )
            self.upload_file(source, self.start_video, title=name, mode="loop")
            run_due_jobs()
            items.append(self.program.items.get())
        self.assertEqual([i.display_title for i in items], ["This week", "Next week"])
        self.assertEqual(items[0].mode, ICProgramItem.Mode.LOOP)
        video = ICVideo.objects.get()
        self.assertEqual(Path(video.file.path).read_bytes(), source.read_bytes())
        self.assertFalse(MediaJob.objects.filter(kind="transcode").exists())
        self.assertEqual(readiness.item_problems(items[0]), [])
        page = self.client.get(reverse("ic_program_edit", args=[self.program.pk]))
        self.assertContains(page, "Slideshow or trailer")

    @unittest.skipUnless(FFMPEG_AVAILABLE, "needs ffmpeg and ffprobe")
    def test_a_film_uploaded_as_a_trailer_by_mistake_can_be_uploaded_as_a_film(self):
        today = timezone.localdate()
        self.program = ICProgram.objects.create(
            name="This week", start_date=today, end_date=today
        )
        source = make_mp4(self._ic_tmp / "film.mp4")
        self.upload_file(source, self.start_video)
        run_due_jobs()
        refused = self.upload_file(source)
        run_due_jobs()
        self.assertIn("This week", ICUpload.objects.get(pk=refused["id"]).error)
        self.program.items.all().delete()
        self.upload_file(source)
        run_due_jobs()
        self.assertTrue(self.playlist.contents.filter(resource=self.resource).exists())

    def test_a_refused_file_gives_no_access_to_the_film(self):
        self.assertEqual(self.start(8, filename="amelie.mov").status_code, 400)
        self.assertFalse(ResourceAccess.objects.filter(resource=self.resource).exists())

    @unittest.skipUnless(FFMPEG_AVAILABLE, "needs ffmpeg and ffprobe")
    def test_a_check_repeated_after_a_restart_changes_nothing(self):
        today = timezone.localdate()
        self.program = ICProgram.objects.create(
            name="This week", start_date=today, end_date=today
        )
        source = make_mp4(self._ic_tmp / "trailer.mp4")
        upload = self.upload_file(source, self.start_video)
        run_due_jobs()
        MediaJob.objects.update(status=MediaJob.Status.RUNNING)
        jobs.recover_interrupted_jobs()
        run_due_jobs()
        self.assertEqual(MediaJob.objects.get().status, MediaJob.Status.SUCCEEDED)
        self.assertEqual(
            ICUpload.objects.get(pk=upload["id"]).status, ICUpload.Status.DONE
        )
        self.assertEqual(self.program.items.count(), 1)

    def test_deleting_a_program_deletes_its_partial_uploads(self):
        today = timezone.localdate()
        self.program = ICProgram.objects.create(
            name="This week", start_date=today, end_date=today
        )
        upload = ICUpload.objects.get(pk=self.start_video(8).json()["id"])
        self.assertTrue(upload.part_path.exists())
        self.client.post(reverse("ic_program_delete", args=[self.program.pk]))
        self.assertFalse(upload.part_path.exists())

    def test_a_trailer_is_checked_before_waiting_transcodes(self):
        MediaJob.objects.create(kind=MediaJob.Kind.TRANSCODE)
        check = MediaJob.objects.create(kind=MediaJob.Kind.INGEST)
        self.assertEqual(jobs.claim_next(), check)

    def test_a_rejected_trailer_says_why_on_the_program_page(self):
        today = timezone.localdate()
        self.program = ICProgram.objects.create(
            name="This week", start_date=today, end_date=today
        )
        self.upload_file(self._write(b"not a video"), self.start_video)
        with mock.patch.object(
            jobs.media, "probe", side_effect=jobs.media.MediaError("Not a video.")
        ):
            run_due_jobs()
        self.assertFalse(self.program.items.exists())
        page = self.client.get(reverse("ic_program_edit", args=[self.program.pk]))
        self.assertContains(page, "Not a video.")

    def test_replacing_a_master_deletes_the_old_bytes_after_commit(self):
        previous = make_master(self.resource)
        previous_path = Path(previous.file.path)
        self.upload_file(self._write(b"a replacement master " * 400))
        probe = mock.Mock(apply_to=lambda resource_file: None)
        with (
            mock.patch.object(jobs.media, "probe", return_value=probe),
            self.captureOnCommitCallbacks(execute=True),
        ):
            job = jobs.claim_next()
            jobs.run(job)
        self.assertEqual(job.status, MediaJob.Status.SUCCEEDED, job.error)
        self.assertFalse(ResourceFile.objects.filter(pk=previous.pk).exists())
        self.assertFalse(previous_path.exists())
        master = ResourceFile.objects.get(
            resource=self.resource, is_projection_file=True
        )
        self.assertTrue(Path(master.file.path).exists())

    def test_any_ingest_failure_fails_the_upload_and_frees_its_space(self):
        upload = self.upload_file(self._write(b"a master " * 400))
        with (
            mock.patch.object(
                jobs.media, "probe", return_value=mock.Mock(apply_to=lambda f: None)
            ),
            mock.patch.object(jobs, "file_xxh64", side_effect=OSError("disk error")),
        ):
            jobs.run(jobs.claim_next())
        row = ICUpload.objects.get(pk=upload["id"])
        self.assertEqual(row.status, ICUpload.Status.FAILED)
        self.assertIn("disk error", row.error)
        self.assertFalse(row.part_path.exists())

    def _write(self, data):
        path = self._ic_tmp / "upload.mp4"
        path.write_bytes(data)
        return path


class ReleaseMasterTests(ICTempDirsMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.master = make_master(ResourceFactory())

    def verify_on_booth(self, checksum=None):
        """The booth's run report listing its verified copy of the master."""
        ICBoothReport.objects.update_or_create(
            pk=1,
            defaults={"report": {"verified": [checksum or self.master.checksum]}},
        )

    def test_blockers_until_sd_exists_and_the_booth_verified_its_copy(self):
        self.assertIn(
            "the SD transcode has not finished", jobs.release_blockers(self.master)
        )
        make_sd_file(self.master)
        self.assertIn(
            "the booth has not verified its copy yet",
            jobs.release_blockers(self.master),
        )
        self.verify_on_booth(checksum="ffffffffffffffff")
        self.assertTrue(jobs.release_blockers(self.master))
        self.verify_on_booth()
        self.assertEqual(jobs.release_blockers(self.master), [])

    def test_release_deletes_the_bytes_and_keeps_the_row(self):
        self.assertFalse(jobs.release_if_ready(self.master))
        make_sd_file(self.master)
        self.verify_on_booth()
        path = Path(self.master.file.path)
        with self.captureOnCommitCallbacks(execute=True):
            self.assertTrue(jobs.release_if_ready(self.master))
        self.master.refresh_from_db()
        self.assertIsNotNone(self.master.master_released_at)
        self.assertFalse(path.exists())


class VideoRetentionTests(ICTempDirsMixin, TestCase):
    @override_settings(IC_VIDEO_RETENTION_DAYS=10)
    def test_files_go_a_set_time_after_their_last_program_ends(self):
        today = timezone.localdate()

        def program(days_ago):
            end = today - timedelta(days=days_ago)
            return ICProgram.objects.create(name="p", start_date=end, end_date=end)

        kept = make_video_item(program(10), "kept").video
        ICProgramItem.objects.create(program=program(9), video=kept, title="again")
        expired = make_video_item(program(10), "expired").video
        jobs.cleanup_videos()
        self.assertTrue(kept.bytes_on_this_server)
        # The ended program still lists what it showed.
        self.assertFalse(expired.bytes_on_this_server)
        self.assertEqual(readiness.item_problems(expired.items.get()), [])

    @override_settings(IC_VIDEO_RETENTION_DAYS=10)
    def test_an_ended_program_says_when_its_videos_are_deleted(self):
        end = timezone.localdate() - timedelta(days=9)
        program = ICProgram.objects.create(name="p", start_date=end, end_date=end)
        make_video_item(program, "trailer")
        self.client.force_login(make_ic_editor())
        url = reverse("ic_program_edit", args=[program.pk])
        tomorrow = date_format(end + timedelta(days=10), "F j, Y")
        self.assertContains(self.client.get(url), f"delete this file on {tomorrow}")
        jobs.cleanup_videos(timezone.now() + timedelta(days=1))
        self.assertContains(self.client.get(url), "This file has been deleted")
        # A current program doesn't mention it.
        program.end_date = timezone.localdate()
        program.save()
        self.assertNotContains(self.client.get(url), "This file has been deleted")

    def test_a_removed_video_is_kept_for_four_days(self):
        now = timezone.now()
        today = timezone.localdate(now)
        program = ICProgram.objects.create(name="p", start_date=today, end_date=today)
        item = make_video_item(program, "removed")
        video = item.video
        item.delete()
        jobs.cleanup_videos(now)
        # Using it again starts the four days over.
        item = ICProgramItem.objects.create(program=program, video=video, title="back")
        jobs.cleanup_videos(now + timedelta(days=2))
        item.delete()
        jobs.cleanup_videos(now + timedelta(days=3))
        jobs.cleanup_videos(now + timedelta(days=6))
        self.assertTrue(video.bytes_on_this_server)
        jobs.cleanup_videos(now + timedelta(days=7))
        self.assertFalse(video.bytes_on_this_server)
        self.assertFalse(ICVideo.objects.filter(pk=video.pk).exists())
