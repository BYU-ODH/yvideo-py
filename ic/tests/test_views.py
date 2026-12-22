"""IC views on production: management, the preview player, and the sync API."""

import json
from pathlib import Path
import re

from django.test import TestCase
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from reversion.models import Version

from core.factories import PlaylistFactory
from core.factories import PlaylistUserAccessFactory
from core.factories import ResourceFactory
from core.factories import UserFactory
from core.models import PlaylistRole
from core.models import Resource
from core.models import ResourceFile
from ic import readiness
from ic.models import ICBoothReport
from ic.models import ICProgram
from ic.models import ICProgramItem
from ic.sync.bundle import build_bundle
from ic.testing import ICTempDirsMixin
from ic.testing import make_ic_editor
from ic.testing import make_master
from ic.testing import make_program_scenario
from ic.testing import make_sd_file
from ic.testing import make_video_item


class ManagementAccessTests(ICTempDirsMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.scenario = make_program_scenario()
        self.program = self.scenario["program"]
        self.item = self.scenario["film_item"]

    def test_only_ic_editors_get_in(self):
        p, i = self.program.pk, self.item.pk
        self.client.force_login(UserFactory(instructor=True))
        for method, url in (
            ("get", reverse("ic_manage_dashboard")),
            ("post", reverse("ic_program_delete", args=[p])),
            ("get", reverse("ic_control", args=[p])),
            ("get", reverse("ic_film_add")),
            ("post", reverse("ic_video_upload_create", args=[p])),
            ("get", reverse("ic_item_media", args=[i])),
        ):
            with self.subTest(url=url):
                self.assertEqual(getattr(self.client, method)(url).status_code, 403)
        self.assertTrue(ICProgram.objects.filter(pk=p).exists())


class ProgramEditingTests(ICTempDirsMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.scenario = make_program_scenario()
        self.program = self.scenario["program"]
        self.client.force_login(self.scenario["editor"])

    def test_program_changes_are_recorded_as_revisions(self):
        today = timezone.localdate().isoformat()
        response = self.client.post(
            reverse("ic_program_new"),
            {"name": "Parasite", "start_date": today, "end_date": today, "notes": ""},
        )
        program = ICProgram.objects.get(name="Parasite")
        self.assertRedirects(response, reverse("ic_program_edit", args=[program.pk]))
        self.assertEqual(Version.objects.get_for_object(program).count(), 1)
        # Reorders (queryset updates) and deletes are in the history too.
        item = self.program.items.order_by("position").first()
        self.client.post(
            reverse("ic_item_move", args=[self.program.pk, item.pk]),
            {"direction": "down"},
        )
        self.assertEqual(Version.objects.get_for_object(self.program).count(), 1)
        self.client.post(reverse("ic_program_delete", args=[self.program.pk]))
        self.assertEqual(Version.objects.get_deleted(ICProgram).count(), 1)

    def test_rejected_details_say_why_and_are_not_saved(self):
        response = self.client.post(
            reverse("ic_program_edit", args=[self.program.pk]),
            {"name": "Renamed", "start_date": "2020-01-02", "end_date": "2020-01-01"},
        )
        self.assertContains(
            response, "The program can't end before it starts.", status_code=400
        )
        self.program.refresh_from_db()
        self.assertNotEqual(self.program.name, "Renamed")

    def test_add_move_and_remove_items(self):
        extra = self.scenario["feature"]
        self.client.post(
            reverse("ic_item_add", args=[self.program.pk]),
            {"content_id": extra.pk, "mode": "once"},
        )
        self.assertEqual(self.program.items.count(), 3)
        first = self.program.items.order_by("position").first()
        self.client.post(
            reverse("ic_item_move", args=[self.program.pk, first.pk]),
            {"direction": "down"},
        )
        self.assertEqual(self.program.items.order_by("position")[1].pk, first.pk)
        self.client.post(reverse("ic_item_delete", args=[self.program.pk, first.pk]))
        self.assertEqual(
            list(
                self.program.items.values_list("position", flat=True).order_by(
                    "position"
                )
            ),
            [0, 1],
        )

    def test_only_ic_playlist_contents_can_be_added(self):
        from core.factories import ContentFactory

        outside = ContentFactory(playlist=PlaylistFactory(is_ic=False))
        response = self.client.post(
            reverse("ic_item_add", args=[self.program.pk]), {"content_id": outside.pk}
        )
        self.assertEqual(response.status_code, 404)

    def test_a_disc_needs_only_a_title(self):
        add_url = reverse("ic_disc_item_add", args=[self.program.pk])
        self.assertEqual(self.client.post(add_url, {"title": " "}).status_code, 400)
        self.client.post(add_url, {"title": "Late Spring"})
        item = self.program.items.last()
        self.assertEqual(item.display_title, "Late Spring")
        self.assertEqual(readiness.item_problems(item), [])
        page_url = reverse("ic_program_edit", args=[self.program.pk])
        self.assertContains(self.client.get(page_url), "DVD/Blu-ray")
        self.client.post(
            reverse("ic_item_update", args=[self.program.pk, item.pk]),
            {f"item-{item.pk}-title": "Early Summer"},
        )
        item.refresh_from_db()
        self.assertEqual(item.title, "Early Summer")

    def test_item_settings_save_as_they_change(self):
        """The program page posts each change at once; nothing waits for a Save button."""
        item = self.scenario["film_item"]
        prefix = f"item-{item.pk}"
        page = self.client.get(reverse("ic_program_edit", args=[self.program.pk]))
        update_url = reverse("ic_item_update", args=[self.program.pk, item.pk])
        self.assertContains(page, f'hx-post="{update_url}"')
        self.assertContains(page, 'hx-trigger="change"')
        response = self.client.post(
            update_url,
            {
                f"{prefix}-mode": "once",
                f"{prefix}-auto_advance": "on",
                f"{prefix}-subtitles": "burned_in",
            },
            HTTP_HX_REQUEST="true",
        )
        self.assertRedirects(
            response, reverse("ic_program_edit", args=[self.program.pk])
        )
        item.refresh_from_db()
        self.assertTrue(item.auto_advance)
        self.assertEqual(item.subtitles, ICProgramItem.Subtitles.BURNED_IN)
        # A looping item never ends, so it can't start the next one.
        self.client.post(
            update_url,
            {
                f"{prefix}-mode": "loop",
                f"{prefix}-auto_advance": "on",
                f"{prefix}-subtitles": "burned_in",
            },
        )
        item.refresh_from_db()
        self.assertEqual(item.mode, ICProgramItem.Mode.LOOP)
        self.assertFalse(item.auto_advance)


class TrailerTitleTests(ICTempDirsMixin, TestCase):
    def test_a_blank_title_is_explained_and_not_saved(self):
        program = make_program_scenario()["program"]
        item = make_video_item(program, "Trailer")
        self.client.force_login(make_ic_editor())
        url = reverse("ic_item_update", args=[program.pk, item.pk])
        prefix = f"item-{item.pk}"
        page = self.client.post(url, {f"{prefix}-title": " ", f"{prefix}-mode": "loop"})
        self.assertContains(page, "This field is required.")
        item.refresh_from_db()
        self.assertEqual(item.title, "Trailer")


class ReuseTrailerTests(ICTempDirsMixin, TestCase):
    def test_a_trailer_is_added_to_a_second_program_without_an_upload(self):
        today = timezone.localdate()
        first, second = (
            ICProgram.objects.create(name=name, start_date=today, end_date=today)
            for name in ("This week", "Next week")
        )
        item = make_video_item(first, "Trailer")
        self.client.force_login(make_ic_editor())
        page_url = reverse("ic_program_edit", args=[second.pk])
        self.assertContains(self.client.get(page_url), "Trailer — This week")
        data = {"item_id": item.pk, "mode": "loop"}
        add_url = reverse("ic_video_item_add", args=[second.pk])
        self.assertRedirects(self.client.post(add_url, data), page_url)
        added = second.items.get()
        self.assertEqual(added.video, item.video)
        self.assertEqual((added.title, added.mode), ("Trailer", "loop"))

        # Its file is deleted while the page is open.
        Path(item.video.file.path).unlink()
        page = self.client.post(add_url, data, follow=True)
        self.assertContains(page, "has been deleted")
        self.assertNotContains(page, "Trailer — ")
        self.assertEqual(second.items.count(), 1)


class AddFilmTests(ICTempDirsMixin, TestCase):
    """An IC editor adds films without an admin or lab assistant."""

    def setUp(self):
        super().setUp()
        self.editor = make_ic_editor()
        self.playlist = PlaylistFactory(owner=self.editor, is_ic=True)
        self.client.force_login(self.editor)
        self.film = ResourceFactory(name="Tokyo Story")

    def test_a_film_already_in_y_video_is_found_and_can_be_uploaded_for(self):
        found = self.client.get(reverse("ic_film_add"), {"q": "tokyo"})
        upload_url = reverse("ic_projection_upload", args=[self.film.pk])
        self.assertContains(found, upload_url)
        self.assertContains(self.client.get(upload_url), self.playlist.name)

    def test_a_new_film_is_described_then_uploaded(self):
        response = self.client.post(
            reverse("ic_film_add"),
            {
                "name": "Late Spring",
                "name_disambiguator": "1949",
                "imdb_id": "https://www.imdb.com/title/tt0041154/",
            },
        )
        film = Resource.objects.get(name="Late Spring")
        self.assertRedirects(response, reverse("ic_projection_upload", args=[film.pk]))
        self.assertEqual(film.imdb_id, "tt0041154")
        self.assertEqual(film.requester_username, self.editor.username)
        self.assertTrue(film.physical_copy_exists)

    def test_describing_a_film_that_exists_points_to_it(self):
        self.film.imdb_id = "tt0046438"
        self.film.save()
        response = self.client.post(
            reverse("ic_film_add"), {"name": "Tokyo monogatari", "imdb_id": "tt0046438"}
        )
        self.assertContains(response, "already has this IMDb ID", status_code=400)
        self.assertEqual(Resource.objects.count(), 1)

    def test_a_film_with_a_master_joins_a_playlist_without_an_upload(self):
        sd = make_sd_file(make_master(self.film))
        url = reverse("ic_film_add_to_playlist", args=[self.film.pk])
        data = {"playlist": self.playlist.pk, "acknowledged_compliance": "on"}
        self.assertEqual(self.client.post(url, data).status_code, 400)
        self.assertFalse(self.playlist.contents.exists())
        data["acknowledged_fair_use_limitation"] = "on"
        for _ in range(2):
            self.assertRedirects(
                self.client.post(url, data),
                reverse("playlist_info", args=[self.playlist.pk]),
            )
        content = self.playlist.contents.get()
        self.assertEqual(content.resource_file, sd)
        self.assertTrue(self.editor.can_access_resource(self.film))
        content.resource_file = ResourceFile.objects.create(
            resource=self.film, version="dvd rip", file="x/dvd.mp4", checksum="1"
        )
        content.save()
        page = self.client.post(url, data, follow=True)
        self.assertContains(page, "made from the master")


class PreviewPlayerTests(ICTempDirsMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.scenario = make_program_scenario()
        self.client.force_login(self.scenario["editor"])

    def test_player_data_uses_the_items_subtitle_choice(self):
        film = self.scenario["film_item"]
        data = self.client.get(reverse("ic_item_player_data", args=[film.pk])).json()
        self.assertEqual(len(data["subtitleTracks"]), 1)
        self.assertTrue(data["subtitleTracks"][0]["default"])
        self.assertEqual(data["media_url"], reverse("ic_item_media", args=[film.pk]))
        self.assertTrue(any(a["type"] == "blur" for a in data["annotations"]))
        film.subtitles = ICProgramItem.Subtitles.BURNED_IN
        film.save()
        data = self.client.get(reverse("ic_item_player_data", args=[film.pk])).json()
        self.assertEqual(data["subtitleTracks"], [])

    def test_preview_streams_the_sd_file_never_the_master(self):
        film = self.scenario["film_item"]
        response = self.client.get(
            reverse("ic_item_media", args=[film.pk]), HTTP_RANGE="bytes=0-3"
        )
        self.assertEqual(response.status_code, 206)
        body = b"".join(response.streaming_content)
        self.assertEqual(
            body, Path(film.content.resource_file.file.path).read_bytes()[:4]
        )
        self.assertNotEqual(
            body, Path(film.projection_file().file.path).read_bytes()[:4]
        )

    def test_a_trailer_previews_from_its_only_file(self):
        item = make_video_item(self.scenario["program"], "Trailer", b"trailer")
        data = self.client.get(reverse("ic_item_player_data", args=[item.pk])).json()
        self.assertEqual((data["annotations"], data["subtitleTracks"]), ([], []))
        response = self.client.get(data["media_url"])
        self.assertEqual(b"".join(response.streaming_content), b"trailer")

    def test_output_page_loads_nothing_from_the_network(self):
        program = self.scenario["program"]
        for url in (
            reverse("ic_output"),
            reverse("ic_control", args=[program.pk]),
            reverse("ic_control_index"),
        ):
            html = self.client.get(url).content.decode()
            loaded = re.findall(r'(?:src|href)="([^"]+)"', html)
            with self.subTest(url=url):
                self.assertTrue(loaded)
                self.assertEqual(
                    [u for u in loaded if re.match(r"(https?:)?//", u)], []
                )


class PlaylistToggleTests(ICTempDirsMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.scenario = make_program_scenario()
        self.playlist = self.scenario["playlist"]

    def test_ic_editor_can_change_is_ic_for_their_own_playlist(self):
        editor = make_ic_editor()
        playlist = PlaylistFactory(owner=editor, is_ic=False)
        self.client.force_login(editor)

        for is_ic in (True, False):
            with self.subTest(is_ic=is_ic):
                response = self.client.post(
                    reverse("update_playlist_settings", args=[playlist.pk]),
                    {"is_ic": "on" if is_ic else ""},
                )

                self.assertEqual(response.status_code, 200)
                playlist.refresh_from_db()
                self.assertEqual(playlist.is_ic, is_ic)

    def test_ic_editor_cannot_change_is_ic_for_another_owners_playlist(self):
        editor = make_ic_editor()
        self.client.force_login(editor)

        for collaborator in (False, True):
            for is_ic in (True, False):
                with self.subTest(collaborator=collaborator, is_ic=is_ic):
                    playlist = PlaylistFactory(is_ic=not is_ic)
                    if collaborator:
                        PlaylistUserAccessFactory(
                            playlist=playlist,
                            user=editor,
                            playlist_role=PlaylistRole.COLLABORATOR,
                        )

                    response = self.client.post(
                        reverse("update_playlist_settings", args=[playlist.pk]),
                        {"is_ic": "on" if is_ic else ""},
                    )

                    self.assertEqual(response.status_code, 200 if collaborator else 403)
                    playlist.refresh_from_db()
                    self.assertEqual(playlist.is_ic, not is_ic)

    def test_non_ic_owner_cannot_change_is_ic(self):
        owner = UserFactory(instructor=True)
        self.assertFalse(owner.is_ic_editor)
        self.client.force_login(owner)

        for is_ic in (True, False):
            with self.subTest(is_ic=is_ic):
                playlist = PlaylistFactory(owner=owner, is_ic=not is_ic)
                response = self.client.post(
                    reverse("update_playlist_settings", args=[playlist.pk]),
                    {"is_ic": "on" if is_ic else ""},
                )

                self.assertEqual(response.status_code, 200)
                playlist.refresh_from_db()
                self.assertEqual(playlist.is_ic, not is_ic)


@override_settings(IC_SYNC_TOKEN="booth-token")
class SyncAPITests(ICTempDirsMixin, TestCase):
    token = "booth-token"

    def setUp(self):
        super().setUp()
        self.scenario = make_program_scenario()

    def get(self, name, *args, token=None, **headers):
        return self.client.get(
            reverse(name, args=args),
            HTTP_AUTHORIZATION=f"Bearer {token if token is not None else self.token}",
            **headers,
        )

    def test_token_required(self):
        self.assertEqual(self.client.get(reverse("ic_sync_manifest")).status_code, 401)
        self.assertEqual(self.get("ic_sync_manifest", token="wrong").status_code, 401)
        self.assertEqual(self.get("ic_sync_manifest").status_code, 200)
        self.assertIsNone(ICBoothReport.get().last_seen_at)
        self.assertEqual(self.get("ic_sync_check").status_code, 200)
        self.assertIsNotNone(ICBoothReport.get().last_seen_at)

    def post(self, name, data):
        return self.client.post(
            reverse(name),
            data=json.dumps(data),
            content_type="application/json",
            HTTP_AUTHORIZATION=f"Bearer {self.token}",
        )

    def test_masters_outside_syncable_programs_are_refused(self):
        master = self.scenario["film_item"].projection_file()
        ICProgram.objects.all().delete()
        self.assertEqual(
            self.get("ic_sync_projection_file", master.checksum).status_code, 403
        )

    def test_the_booth_gets_a_trailer_only_while_a_program_needs_it(self):
        item = make_video_item(self.scenario["program"], "Trailer", b"trailer")
        manifest = self.get("ic_sync_manifest").json()
        entry = manifest["programs"][0]["items"][-1]
        self.assertEqual(entry["title"], "Trailer")
        self.assertIn(entry["master"], [f["xxh64"] for f in manifest["files"]])
        response = self.get("ic_sync_projection_file", entry["master"])
        self.assertEqual(b"".join(response.streaming_content), b"trailer")
        item.delete()
        self.assertEqual(
            self.get("ic_sync_projection_file", entry["master"]).status_code, 403
        )

    def report(self, xxh64):
        master = self.scenario["film_item"].projection_file()
        return master, {
            "status": "succeeded",
            "applied_manifest_hash": "abc",
            "verified": [xxh64],
        }

    def test_status_report_is_kept_and_releases_the_master(self):
        master, report = self.report(
            self.scenario["film_item"].projection_file().checksum
        )
        response = self.post("ic_sync_status", report)
        self.assertEqual(response.status_code, 200)
        master.refresh_from_db()
        self.assertIsNotNone(master.master_released_at)
        booth = ICBoothReport.get()
        self.assertEqual(booth.report["status"], "succeeded")
        self.assertEqual(booth.applied_manifest_hash, "abc")


class DashboardTests(ICTempDirsMixin, TestCase):
    """What IC editors see about the booth, from its last report."""

    def setUp(self):
        super().setUp()
        self.scenario = make_program_scenario()
        self.client.force_login(self.scenario["editor"])

    def test_the_booth_section_and_readiness_follow_its_last_report(self):
        masters = ResourceFile.objects.filter(is_projection_file=True)
        booth = ICBoothReport.objects.create(
            pk=1,
            last_seen_at=timezone.now(),
            report={"failed_files": [{"name": "x", "error": "Disk full"}]},
        )
        page = self.client.get(reverse("ic_manage_dashboard"))
        self.assertContains(page, "Disk full")
        self.assertContains(page, "have a verified copy of this file yet")

        booth.report = {
            "applied_manifest_hash": build_bundle()[1],
            "verified": [m.checksum for m in masters],
        }
        booth.save()
        page = self.client.get(reverse("ic_manage_dashboard"))
        self.assertNotContains(page, "have a verified copy")
        self.assertContains(page, "✅ Yes")

        program = self.scenario["program"]
        program.items.first().delete()
        page = self.client.get(reverse("ic_manage_dashboard"))
        self.assertContains(page, "Production has changes the booth")


class UseSDFileTests(ICTempDirsMixin, TestCase):
    def test_ic_contents_switch_to_the_sd_file_made_from_the_master(self):
        scenario = make_program_scenario()
        content = scenario["feature"]
        sd = content.resource_file
        content.resource_file = ResourceFile.objects.create(
            resource=content.resource, version="dvd rip", file="x/dvd.mp4", checksum="1"
        )
        content.save()
        self.client.force_login(UserFactory(admin=True))
        response = self.client.post(
            reverse("ic_resource_use_sd", args=[content.resource_id])
        )
        self.assertRedirects(response, reverse("ic_manage_resources"))
        content.refresh_from_db()
        self.assertEqual(content.resource_file, sd)


class ScheduledContentDeletionTests(ICTempDirsMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.scenario = make_program_scenario()
        self.client.force_login(self.scenario["editor"])

    def test_deleting_a_scheduled_video_or_playlist_explains_why_not(self):
        feature = self.scenario["feature"]
        response = self.client.delete(reverse("delete_content", args=[feature.pk]))
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response["Content-Type"], "text/plain")
        self.assertIn("International Cinema program", response.content.decode())
        response = self.client.delete(
            reverse("delete_playlist", args=[self.scenario["playlist"].pk])
        )
        self.assertEqual(response.status_code, 409)
        self.assertTrue(feature.__class__.objects.filter(pk=feature.pk).exists())
