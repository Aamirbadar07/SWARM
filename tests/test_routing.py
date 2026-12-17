import os
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from backend import routing

ORDER = {
    "people": 50,
    "budget": 500000,
    "deadline": 960,
    "categories": ["snack", "beverage", "dessert"],
    "vegetarian": True,
}
TEXT = "Vegetarian refreshments for 50 people under INR 5000 before 4 PM"


class RouterTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "SWARM_ALLOW_MODEL": "yes",
                    "GOOGLE_API_KEY": "test",
                    "GEMINI_MODEL": "test",
                    "SWARM_ALLOW_OPENROUTER": "yes",
                    "OPENROUTER_API_KEY": "test",
                    "SWARM_ALLOW_NVIDIA": "no",
                },
            )
        )
        self.g = self.enterContext(
            patch.object(routing, "extract", new_callable=AsyncMock)
        )
        self.chat = self.enterContext(
            patch.object(httpx.AsyncClient, "post", new_callable=AsyncMock)
        )
        self.chat.return_value = httpx.Response(
            200,
            request=httpx.Request("POST", "https://example.invalid"),
            json={
                "choices": [
                    {
                        "message": {
                            "content": routing.Answer(
                                request=ORDER, clarification=""
                            ).model_dump_json()
                        }
                    }
                ]
            },
        )
        routing.cooldown.clear()
        self.addCleanup(routing.cooldown.clear)

    async def test_primary(self):
        self.g.return_value = ORDER
        self.assertEqual((await routing.interpret(TEXT, {}))[0], ORDER)
        self.chat.assert_not_called()

    async def test_limit(self):
        self.g.side_effect = httpx.HTTPStatusError(
            "secret",
            request=None,
            response=httpx.Response(429, headers={"retry-after": "600"}),
        )
        data, source = await routing.interpret(TEXT, {})
        self.assertEqual(data, ORDER)
        self.assertNotIn("secret", source)
        self.assertIn("rate limited", source)
        self.assertEqual(self.chat.call_args.kwargs["json"]["model"], "openrouter/free")
        self.assertGreater(routing.cooldown["Gemini"] - routing.monotonic(), 590)
        await routing.interpret(TEXT, {})
        self.g.assert_awaited_once()

    async def test_free_edit(self):
        self.assertEqual(
            (await routing.interpret("Budget INR 4000", ORDER))[0]["budget"], 400000
        )
        self.g.assert_not_called()
        self.chat.assert_not_called()

    async def test_no_consent(self):
        os.environ.update(SWARM_ALLOW_OPENROUTER="no", SWARM_ALLOW_MODEL="no")
        self.assertEqual((await routing.interpret(TEXT, {}))[0]["budget"], 500000)
        self.g.assert_not_called()
        self.chat.assert_not_called()

    async def test_offline(self):
        self.g.side_effect = TimeoutError()
        self.chat.side_effect = httpx.ConnectError("private")
        data, source = await routing.interpret(TEXT, {})
        self.assertIn("Local rules", source)
        self.assertEqual(data["people"], 50)

    async def test_nvidia_isolation(self):
        os.environ.update(
            SWARM_ALLOW_MODEL="no",
            SWARM_ALLOW_OPENROUTER="no",
            SWARM_ALLOW_NVIDIA="yes",
            NVIDIA_API_KEY="test-nv",
            NVIDIA_MODEL="fixture",
        )
        result, source = await routing.interpret(TEXT, {})
        self.assertEqual(result, ORDER)
        self.assertEqual(source, "NVIDIA interpretation")
        self.assertEqual(
            self.chat.call_args.args[0],
            "https://integrate.api.nvidia.com/v1/chat/completions",
        )
        self.assertEqual(
            self.chat.call_args.kwargs["headers"]["Authorization"], "Bearer test-nv"
        )
        self.assertNotIn("provider", self.chat.call_args.kwargs["json"])

    async def test_nvidia_unauthorized(self):
        os.environ.update(
            NVIDIA_API_KEY="first", NVIDIA_API_KEY_2="second", NVIDIA_MODEL="fixture"
        )
        denied = httpx.Response(
            401, request=httpx.Request("POST", "https://example.invalid")
        )
        self.chat.side_effect = [denied, self.chat.return_value, self.chat.return_value]
        await routing.nvidia_chat(TEXT, {})
        await routing.nvidia_chat(TEXT, {})
        self.assertEqual(
            [
                call.kwargs["headers"]["Authorization"]
                for call in self.chat.await_args_list
            ],
            ["Bearer first", "Bearer second", "Bearer second"],
        )

    async def test_nvidia_limit(self):
        os.environ.update(
            SWARM_ALLOW_MODEL="no",
            SWARM_ALLOW_OPENROUTER="no",
            SWARM_ALLOW_NVIDIA="yes",
            NVIDIA_API_KEY="first",
            NVIDIA_API_KEY_2="second",
            NVIDIA_MODEL="fixture",
        )
        self.chat.return_value = httpx.Response(
            429, request=httpx.Request("POST", "https://example.invalid")
        )
        for _ in range(2):
            _data, source = await routing.interpret(TEXT, {})
            self.assertIn("Local rules", source)
        self.chat.assert_awaited_once()

    async def test_safe_provider_status(self):
        self.g.side_effect = httpx.HTTPStatusError(
            "secret", request=None, response=httpx.Response(403)
        )
        self.chat.side_effect = httpx.ReadTimeout("secret")
        _, source = await routing.interpret(TEXT, {})
        self.assertIn("access denied (403)", source)
        self.assertIn("timed out", source)
        self.assertNotIn("secret", source)
        _, source = await routing.interpret(TEXT, {})
        self.assertIn("s left", source)
