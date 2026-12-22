from django.test import TestCase
from django.test import modify_settings
from django.test import override_settings
from django.urls import reverse

from core.models import Resource
from core.models import User


@modify_settings(
    MIDDLEWARE={"remove": ["mozilla_django_oidc.middleware.SessionRefresh"]}
)
@override_settings(DEBUG=True)
class AdminColumnSortTests(TestCase):
    def test_sorting_resources_by_name_ignores_case_and_leading_articles(self):
        admin_user = User.objects.create_superuser(
            username="admin-byuid", password="password"
        )
        self.client.force_login(admin_user)
        for name in ["banana", "Cherry", "The Apple"]:
            Resource.objects.create(name=name, requester_username="tester")

        response = self.client.get(
            reverse("admin:core_resource_changelist"), {"o": "1"}
        )

        names = [r.name for r in response.context["cl"].result_list]
        self.assertEqual(names, ["The Apple", "banana", "Cherry"])
