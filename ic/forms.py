from django import forms

from core.forms import LegalComplianceForm
from core.intake_approval import CONTENT_ADVISORY_FIELDS
from core.intake_approval import LIBRARY_CHECKOUT_FIELDS
from core.intake_approval import extract_imdb_id
from core.models import Language
from core.models import Playlist
from core.models import Resource

from .films import editable_ic_playlists
from .models import ICProgram
from .models import ICProgramItem


class ICProgramForm(forms.ModelForm):
    class Meta:
        model = ICProgram
        fields = ["name", "start_date", "end_date", "notes"]
        widgets = {
            "start_date": forms.DateInput(attrs={"type": "date"}),
            "end_date": forms.DateInput(attrs={"type": "date"}),
            "notes": forms.Textarea(attrs={"rows": 3}),
        }
        labels = {"notes": "Notes (optional)"}


class ICProgramItemForm(forms.ModelForm):
    class Meta:
        model = ICProgramItem
        fields = ["title", "mode", "auto_advance", "subtitles", "timing_verified"]
        labels = {
            "mode": "Playback",
            "auto_advance": "Start the next item when this one ends",
        }
        help_texts = {"title": "", "auto_advance": ""}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.content_id:
            del self.fields["title"]
        else:
            del self.fields["subtitles"], self.fields["timing_verified"]
            self.fields["title"].required = True
        if self.instance.is_disc:
            del self.fields["mode"], self.fields["auto_advance"]
        elif self["mode"].value() == ICProgramItem.Mode.LOOP:
            # A looping item never ends by itself.
            self.initial["auto_advance"] = False
            self.fields["auto_advance"].disabled = True


class ICFilmForm(forms.ModelForm):
    """A film that isn't in Y-Video yet."""

    imdb_id = forms.CharField(required=False, label="IMDb link or ID (optional)")

    class Meta:
        model = Resource
        fields = [
            "name",
            "name_disambiguator",
            "imdb_id",
            *CONTENT_ADVISORY_FIELDS,
            *LIBRARY_CHECKOUT_FIELDS,
        ]
        labels = {
            "name": "Title",
            "name_disambiguator": "Title disambiguator, such as the year or director (optional)",
        }

    def film_fields(self):
        return [self[name] for name in ("name", "name_disambiguator", "imdb_id")]

    def content_advisory_fields(self):
        return [self[name] for name in CONTENT_ADVISORY_FIELDS]

    def library_checkout_fields(self):
        return [self[name] for name in LIBRARY_CHECKOUT_FIELDS]

    def clean_imdb_id(self):
        value = self.cleaned_data["imdb_id"]
        if not value:
            return None
        imdb_id = extract_imdb_id(value)
        if not imdb_id:
            raise forms.ValidationError(
                "Enter an IMDb link, or a title ID in the form tt1234567."
            )
        existing = Resource.objects.filter(imdb_id__iexact=imdb_id).first()
        if existing is not None:
            raise forms.ValidationError(
                f'"{existing}" already has this IMDb ID. Search for it above instead.'
            )
        return imdb_id


class ICAddToPlaylistForm(LegalComplianceForm):
    playlist = forms.ModelChoiceField(
        queryset=Playlist.objects.none(), label="IC playlist"
    )

    field_order = ["playlist"]

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        playlists = editable_ic_playlists(user)
        self.fields["playlist"].queryset = playlists
        self.fields["playlist"].label_from_instance = lambda playlist: playlist.name
        if len(playlists) == 1:
            self.fields["playlist"].initial = playlists[0]


class ICFilmUploadForm(ICAddToPlaylistForm):
    audio_language = forms.ModelChoiceField(
        queryset=Language.objects.all(),
        required=False,
        label="Audio language (optional)",
    )
    burned_in_subtitles_language = forms.ModelChoiceField(
        queryset=Language.objects.all(),
        required=False,
        label="Burned-in subtitle language (optional)",
    )

    field_order = ["playlist", "audio_language", "burned_in_subtitles_language"]

    def __init__(self, *args, in_playlist, **kwargs):
        super().__init__(*args, **kwargs)
        if in_playlist:
            self.fields["playlist"].required = False
            self.fields["playlist"].initial = None
            self.fields["playlist"].empty_label = "Keep the playlists it's already in"


class ICVideoUploadForm(forms.Form):
    title = forms.CharField(max_length=255)
    mode = forms.ChoiceField(choices=ICProgramItem.Mode.choices, label="Playback")
