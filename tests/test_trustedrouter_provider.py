"""TrustedRouter runs on the shared OpenAI-compatible path with its own key,
models and headers, next to OpenRouter."""
import unittest
from unittest import mock

from news_fetcher import llm_client


class _Resp:
    headers = {}

    def __init__(self, status_code=200, text="ok"):
        self.status_code = status_code
        self._text = text

    def raise_for_status(self):
        pass

    def json(self):
        return {"choices": [{"message": {"content": self._text}}]}


class TrustedRouterTests(unittest.TestCase):
    def setUp(self):
        patchers = [
            # Split routing with both routers set up, so a mix-up would show.
            mock.patch.object(llm_client, "LLM_PROVIDER", "trustedrouter"),
            mock.patch.object(llm_client, "LLM_FAST_PROVIDER", "openrouter"),
            mock.patch.object(llm_client, "OPENROUTER_API_KEY", "or-key"),
            mock.patch.object(llm_client, "OPENROUTER_FAST_MODEL", "or-fast"),
            mock.patch.object(llm_client, "OPENROUTER_HOST", "https://openrouter.ai/api/v1"),
            mock.patch.object(llm_client, "OPENROUTER_SITE_URL", "https://news.example"),
            mock.patch.object(llm_client, "OPENROUTER_APP_NAME", "My news"),
            mock.patch.object(llm_client, "TRUSTEDROUTER_API_KEY", "tr-key"),
            mock.patch.object(llm_client, "TRUSTEDROUTER_MODEL", "tr-main"),
            mock.patch.object(llm_client, "_sync_config", lambda: None),
            mock.patch.dict(llm_client._openai_compatible_probe_cache, clear=True),
        ]
        for p in patchers:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in patchers])

    def test_each_tier_uses_its_own_router_key_and_headers(self):
        with mock.patch.object(llm_client.requests, "post", return_value=_Resp()) as post:
            self.assertEqual(llm_client.generate_text("p", tier=llm_client.TIER_QUALITY), "ok")
            self.assertEqual(llm_client.generate_text("p", tier=llm_client.TIER_FAST), "ok")

        main, fast = post.call_args_list
        self.assertEqual(main.args[0], "https://api.trustedrouter.com/v1/chat/completions")
        self.assertEqual(main.kwargs["headers"], {"Authorization": "Bearer tr-key", "X-Title": "MuckScraper"})
        self.assertEqual(main.kwargs["json"], {"model": "tr-main", "messages": [{"role": "user", "content": "p"}]})
        self.assertEqual(fast.args[0], "https://openrouter.ai/api/v1/chat/completions")
        self.assertEqual(fast.kwargs["headers"], {
            "Authorization": "Bearer or-key", "HTTP-Referer": "https://news.example", "X-Title": "My news",
        })
        self.assertEqual(fast.kwargs["json"]["model"], "or-fast")

    def test_status_check_asks_the_key_endpoint(self):
        # /models is public there, so it would say "up" for a wrong key.
        for code, up in ((200, True), (401, False)):
            llm_client._openai_compatible_probe_cache.clear()
            with mock.patch.object(llm_client.requests, "get", return_value=_Resp(code)) as get:
                self.assertEqual(llm_client.check_llm_status(llm_client.TIER_QUALITY), up)
            self.assertEqual(get.call_args.args[0], "https://api.trustedrouter.com/v1/key")

    def test_needs_a_key_and_a_model(self):
        self.assertTrue(llm_client.is_configured())
        for name in ("TRUSTEDROUTER_API_KEY", "TRUSTEDROUTER_MODEL"):
            with mock.patch.object(llm_client, name, ""):
                self.assertFalse(llm_client.is_configured())

    def test_environment_and_saved_settings(self):
        env = {"TRUSTEDROUTER_API_KEY": "env-key", "TRUSTEDROUTER_MODEL": "env-model"}
        self.addCleanup(llm_client.configure)
        with mock.patch.dict("os.environ", env):
            llm_client.configure({"LLM_PROVIDER": "trustedrouter", "TRUSTEDROUTER_API_KEY": "saved-key"})
            self.assertEqual(llm_client.TRUSTEDROUTER_API_KEY, "saved-key")
            self.assertEqual(llm_client.model_for_tier(llm_client.TIER_FAST), "env-model")

    def test_embeddings_warn_and_use_ollama(self):
        llm_client._warned_embedding_providers.clear()
        self.addCleanup(llm_client._warned_embedding_providers.clear)
        with mock.patch.object(llm_client, "EMBEDDING_PROVIDER", "trustedrouter"), \
             mock.patch.object(llm_client, "_get_embedding_ollama", return_value=[0.1]), \
             mock.patch.object(llm_client.logger, "warning") as warn:
            self.assertEqual(llm_client.get_embedding("text"), [0.1])
        self.assertIn("TrustedRouter", warn.call_args.args[2])


if __name__ == "__main__":
    unittest.main()
