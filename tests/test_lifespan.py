import asyncio

from starlette.types import Receive, Scope, Send

from logline.asgi import Message
from logline.request import RequestLineMiddleware


async def _sends_an_unknown_lifespan_message(scope: Scope, receive: Receive, send: Send) -> None:
    await receive()
    await send({"type": "lifespan.startup.unknown"})


def test_a_lifespan_message_of_another_type_reaches_the_server_untouched() -> None:
    sent: list[Message] = []

    async def receive() -> Message:
        return {"type": "lifespan.startup"}

    async def send(message: Message) -> None:
        sent.append(message)

    asyncio.run(
        RequestLineMiddleware(_sends_an_unknown_lifespan_message)(
            {"type": "lifespan"}, receive, send
        )
    )

    assert sent == [{"type": "lifespan.startup.unknown"}]
