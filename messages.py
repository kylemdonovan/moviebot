"""Discord message formatting."""

MESSAGE_LIMIT = 2000


class InputError(ValueError):
    """A validation error with a message safe to send to Discord."""


async def send_chunks(ctx, message):
    while len(message) > MESSAGE_LIMIT:
        boundary = message.rfind("\n", 0, MESSAGE_LIMIT)
        end = boundary + 1 if boundary > 0 else MESSAGE_LIMIT
        await ctx.send(message[:end])
        message = message[end:]
    if message:
        await ctx.send(message)
