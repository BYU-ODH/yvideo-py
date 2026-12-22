"""/ic/ routes. Production mounts `urlpatterns` (the preview player, IC management and
the booth sync API); the booth's urlconf mounts `booth_urlpatterns`."""

from django.urls import path

from . import views_manage
from . import views_player
from . import views_sync_api

player_urlpatterns = [
    path("", views_player.control_index, name="ic_control_index"),
    path("program/<int:program_id>/", views_player.control, name="ic_control"),
    path("output/", views_player.output, name="ic_output"),
    path(
        "item/<int:item_id>/player-data/",
        views_player.item_player_data,
        name="ic_item_player_data",
    ),
]

booth_urlpatterns = [
    *player_urlpatterns,
    path(
        "file/<str:xxh64>/",
        views_player.local_file,
        name="ic_local_file",
    ),
    path("status/", views_player.status, name="ic_booth_status"),
    path("sync/badge/", views_player.sync_badge, name="ic_sync_badge"),
    path("sync/run/", views_player.sync_run_create, name="ic_sync_run_create"),
    path(
        "sync/run/<uuid:run_id>/",
        views_player.sync_run_detail,
        name="ic_sync_run_detail",
    ),
]

urlpatterns = [
    *player_urlpatterns,
    # The preview plays the SD file.
    path("item/<int:item_id>/media/", views_player.item_media, name="ic_item_media"),
    # Management.
    path("manage/", views_manage.dashboard, name="ic_manage_dashboard"),
    path("manage/programs/new/", views_manage.program_new, name="ic_program_new"),
    path(
        "manage/programs/<int:program_id>/",
        views_manage.program_edit,
        name="ic_program_edit",
    ),
    path(
        "manage/programs/<int:program_id>/delete/",
        views_manage.program_delete,
        name="ic_program_delete",
    ),
    path(
        "manage/programs/<int:program_id>/items/add/",
        views_manage.item_add,
        name="ic_item_add",
    ),
    path(
        "manage/programs/<int:program_id>/items/<int:item_id>/update/",
        views_manage.item_update,
        name="ic_item_update",
    ),
    path(
        "manage/programs/<int:program_id>/items/<int:item_id>/move/",
        views_manage.item_move,
        name="ic_item_move",
    ),
    path(
        "manage/programs/<int:program_id>/items/<int:item_id>/delete/",
        views_manage.item_delete,
        name="ic_item_delete",
    ),
    path(
        "manage/programs/<int:program_id>/items/add-video/",
        views_manage.video_item_add,
        name="ic_video_item_add",
    ),
    path(
        "manage/programs/<int:program_id>/items/add-disc/",
        views_manage.disc_item_add,
        name="ic_disc_item_add",
    ),
    path(
        "manage/programs/<int:program_id>/uploads/",
        views_manage.video_upload_create,
        name="ic_video_upload_create",
    ),
    path("manage/resources/", views_manage.resources, name="ic_manage_resources"),
    path("manage/resources/add/", views_manage.film_add, name="ic_film_add"),
    path(
        "manage/resources/<int:resource_id>/add-to-playlist/",
        views_manage.film_add_to_playlist,
        name="ic_film_add_to_playlist",
    ),
    path(
        "manage/resources/<int:resource_id>/use-sd/",
        views_manage.resource_use_sd,
        name="ic_resource_use_sd",
    ),
    path(
        "manage/resources/<int:resource_id>/projection-upload/",
        views_manage.projection_upload_page,
        name="ic_projection_upload",
    ),
    path(
        "manage/resources/<int:resource_id>/uploads/",
        views_manage.upload_create,
        name="ic_upload_create",
    ),
    path(
        "manage/uploads/<uuid:upload_id>/chunk/",
        views_manage.upload_chunk,
        name="ic_upload_chunk",
    ),
    path(
        "manage/uploads/<uuid:upload_id>/finalize/",
        views_manage.upload_finalize,
        name="ic_upload_finalize",
    ),
    # Booth sync API (bearer token).
    path("sync/manifest/", views_sync_api.manifest, name="ic_sync_manifest"),
    path("sync/check/", views_sync_api.check, name="ic_sync_check"),
    path(
        "sync/files/projection/<str:xxh64>/",
        views_sync_api.projection_file,
        name="ic_sync_projection_file",
    ),
    path("sync/status/", views_sync_api.status, name="ic_sync_status"),
]
