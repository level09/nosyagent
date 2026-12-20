"""Sample rows. `stk db seed` adds them; `stk smoke` renders every page with them."""


async def run(session):
    from sqlalchemy import select
    from stk.user.models import User

    from nosy.assistant.models import Commitment
    from nosy.memory.models import Memory

    user = await session.scalar(select(User).order_by(User.id))
    session.add_all(
        Memory(
            user_id=user.id,
            content=text,
            verified=verified,
            source="user" if verified else "chat",
        )
        for text, verified in [
            ("Prefers short answers on the phone.", True),
            ("Trains three mornings a week.", False),
            ("Is planning a trip in the spring.", False),
        ]
    )
    session.add_all(
        Commitment(user_id=user.id, text=text, status=status)
        for text, status in [
            ("Send the invoice to the accountant", "open"),
            ("Book the dentist", "done"),
        ]
    )
