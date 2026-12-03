from types import SimpleNamespace
from unittest import mock

from django.test import TestCase

from clinic import gemini


class GeminiGenerationLimitTests(TestCase):
    def test_generate_text_applies_output_token_limit_to_sdk_request(self):
        client = mock.Mock()
        client.models.generate_content.return_value = SimpleNamespace(text="A short answer.")

        with (
            mock.patch("clinic.gemini.get_client", return_value=client),
            mock.patch("clinic.gemini.langsmith_api_key", return_value=""),
            mock.patch("clinic.gemini._record_operation"),
        ):
            answer = gemini.generate_text(
                '{"topic": "Find a provider"}',
                max_output_tokens=200,
            )

        self.assertEqual(answer, "A short answer.")
        config = client.models.generate_content.call_args.kwargs["config"]
        self.assertEqual(config.max_output_tokens, 200)
