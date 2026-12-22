"""Putting films in International Cinema playlists."""

from core.models import Content
from core.models import Playlist
from core.models import PlaylistRole
from core.models import ResourceAccess


def editable_ic_playlists(user):
    playlists = Playlist.objects.filter(is_ic=True, archived=False).order_by("name")
    if user.is_superuser:
        return playlists
    return (
        playlists.filter(owner=user)
        | playlists.filter(
            playlistuseraccess__user=user,
            playlistuseraccess__playlist_role=PlaylistRole.COLLABORATOR,
        )
    ).distinct()


def grant_access(resource, *users):
    """IC editors decide for themselves which films they may use."""
    for user in users:
        ResourceAccess.objects.get_or_create(user=user, resource=resource)


def add_to_playlist(sd_file, playlist):
    """Add a film to a playlist, unless it's already there. Returns its content."""
    resource = sd_file.resource
    existing = playlist.contents.filter(resource=resource).first()
    if existing is not None:
        return existing
    # Another film's content may have been renamed to this title.
    base = str(resource)[:240]
    title, number = base, 2
    while playlist.contents.filter(title=title).exists():
        title = f"{base} ({number})"
        number += 1
    return Content.objects.create(title=title, playlist=playlist, resource_file=sd_file)
