from django.test import SimpleTestCase


class HomeRedirectTests(SimpleTestCase):
    def test_home_redirects_to_api_docs(self):
        response = self.client.get("/", follow=False)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/api/docs/")
