import unittest
from unittest.mock import AsyncMock, MagicMock

import discord
from discord.webhook.async_ import async_context

from bot import PersonalBot
from media.captions import format_post_header, parse_author_and_body

URL = "https://x.com/a/status/1"


class MentionTests(unittest.IsolatedAsyncioTestCase):
    """Sends through discord.py's real code; only Discord's HTTP calls are replaced."""

    async def asyncSetUp(self):
        self.bot = PersonalBot()
        self.bot.http.send_message = AsyncMock()
        self.bot._connection.create_message = MagicMock()
        self.channel = self.bot.get_partial_messageable(100)

    def payload(self):
        return self.bot.http.send_message.await_args.kwargs["params"].payload

    async def test_text_from_posts_cannot_ping(self):
        # clean_caption_text drops a literal <@id> as HTML, but decodes an escaped one.
        author, body = parse_author_and_body(
            {
                "author": {"nick": "@everyone", "name": "artist"},
                "content": "@here &lt;@&amp;42&gt; &lt;@99&gt;",
            }
        )
        header, _ = format_post_header(
            author, body, URL, translation="@everyone", ref_author="here", ref_body="<@99>"
        )
        for text in ("[@everyone (@artist)]", "@here <@&42> <@99>", "*<@99>*"):
            self.assertIn(text, header)

        await self.channel.send(content=header)
        self.assertEqual(self.payload()["content"], header)
        self.assertEqual(self.payload().get("allowed_mentions"), {"parse": []})

    async def test_display_names_in_replies_cannot_ping(self):
        await self.channel.get_partial_message(5).reply("On it, <@&42>!", mention_author=False)
        self.assertEqual(
            self.payload()["allowed_mentions"], {"parse": [], "replied_user": False}
        )

    async def test_interaction_replies_cannot_ping(self):
        interaction = MagicMock(_state=self.bot._connection)
        adapter = MagicMock()
        adapter.create_interaction_response = AsyncMock(
            return_value={"interaction": {"id": "1", "type": 2}}
        )
        token = async_context.set(adapter)
        self.addCleanup(async_context.reset, token)
        await discord.InteractionResponse(interaction).send_message("@everyone")
        params = adapter.create_interaction_response.await_args.kwargs["params"]
        self.assertEqual(params.payload["data"].get("allowed_mentions"), {"parse": []})


if __name__ == "__main__":
    unittest.main()