# core/db/session.py
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

from config.settings import DATABASE_URL

# echo=True for debugging
engine = create_async_engine(DATABASE_URL, echo=False, future=True)

AsyncSessionLocal = sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
)

# S-13: a credential EVA manages never lands in the database (a tool result that printed a config, a provider error
# echoed into a stored message or a metrics row). One hook on every write; see core/db/secret_scrub.py.
from core.db.secret_scrub import install as _install_secret_scrub  # noqa: E402

_install_secret_scrub()
