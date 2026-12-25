from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db_url import get_database_url

DATABASE_URL = get_database_url()
if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL is not set")

# pool_pre_ping checks a connection is alive before using it, which matters on hosted databases
# that close idle connections.
engine = create_engine(DATABASE_URL, pool_pre_ping=True)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)