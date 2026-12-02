import asyncio

import pytest

from mikoshi.agents.context.naming import _in_flight, generate_title


def _response(title):
    return {"choices": [{"message": {"content": title, "role": "assistant"}}]}


class _RecordingLLM:
    def __init__(self, response):
        self.response = response
        self.calls = 0

    async def chat_completion(self, **kwargs):
        self.calls += 1
        await asyncio.sleep(0)
        return self.response


@pytest.mark.asyncio
async def test_concurrent_generation_deduplicates(db):
    chat = db.create_chat()
    db.save_message(chat.id, "user", "hello")
    llm = _RecordingLLM(_response("Deduped Title"))

    await asyncio.gather(
        generate_title(chat.id, db, llm, "m"),
        generate_title(chat.id, db, llm, "m"),
    )

    assert llm.calls == 1
    assert db.get_chat(chat.id).title == "Deduped Title"
    assert chat.id not in _in_flight
