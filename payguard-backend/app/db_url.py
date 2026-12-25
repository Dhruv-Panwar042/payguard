import os

from dotenv import load_dotenv

load_dotenv()


def get_database_url():
    """Read DATABASE_URL and make sure SQLAlchemy is told to use the psycopg2 driver.

    Hosting providers often hand out URLs that start with postgres:// or postgresql://.
    Naming the driver explicitly means we never depend on SQLAlchemy's default.
    """
    url = os.getenv("DATABASE_URL")
    if not url:
        return None
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg2://" + url[len(prefix):]
    return url