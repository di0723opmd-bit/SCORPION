import unittest

from provider import ProviderGateway


class FakeCompletions:
    def __init__(self):
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return {"ok": True}


class FakeClient:
    def __init__(self, **kwargs):
        self.config = kwargs
        self.chat = type("Chat", (), {})()
        self.chat.completions = FakeCompletions()


class ProviderGatewayTests(unittest.TestCase):
    def setUp(self):
        self.created = []

        def factory(**kwargs):
            client = FakeClient(**kwargs)
            self.created.append(client)
            return client

        self.gateway = ProviderGateway(client_factory=factory)

    def test_reuses_static_provider_client(self):
        first = self.gateway.client("groq", "key-a", "https://example.test", 30)
        second = self.gateway.client("groq", "key-b", "https://ignored.test", 60)

        self.assertIs(first, second)
        self.assertEqual(len(self.created), 1)

    def test_refreshes_dynamic_provider_when_key_changes(self):
        first = self.gateway.client("cohere", "key-a", "https://example.test", 30, dynamic_key=True)
        second = self.gateway.client("cohere", "key-b", "https://example.test", 30, dynamic_key=True)

        self.assertIsNot(first, second)
        self.assertEqual(len(self.created), 2)

    def test_completion_dispatches_once_with_given_limits(self):
        result = self.gateway.complete(
            "groq",
            api_key="key",
            base_url="https://example.test",
            client_timeout=30,
            model="model",
            messages=[{"role": "user", "content": "hello"}],
            max_tokens=123,
            temperature=0.4,
            request_timeout=17,
        )

        self.assertEqual(result, {"ok": True})
        self.assertEqual(len(self.created), 1)
        self.assertEqual(self.created[0].chat.completions.calls, [{
            "model": "model",
            "messages": [{"role": "user", "content": "hello"}],
            "max_tokens": 123,
            "temperature": 0.4,
            "timeout": 17,
        }])
        self.assertEqual(self.created[0].config["max_retries"], 0)


if __name__ == "__main__":
    unittest.main()
