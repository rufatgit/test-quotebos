import os
from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker
from base import Base

load_dotenv()
DATABASE_URL = os.getenv("DATABASE_URL")
if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL must be configured")
if os.getenv("APP_ENV", "production").strip().lower() == "production":
    try:
        _database_url = make_url(DATABASE_URL)
    except Exception as exc:
        raise RuntimeError("Production DATABASE_URL is invalid") from exc
    if _database_url.get_backend_name() != "postgresql":
        raise RuntimeError("Production DATABASE_URL must use PostgreSQL")
    if _database_url.username != "quotivus_runtime":
        raise RuntimeError("Production DATABASE_URL must connect as quotivus_runtime")
engine = create_engine(DATABASE_URL)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# import os
# from sqlalchemy import create_engine, engine
# from sqlalchemy.ext.declarative import declarative_base
# from sqlalchemy.orm import sessionmaker

# BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# SQLALCHEMY_DATABASE_URL = f"sqlite:///{os.path.join(BASE_DIR, 'test-quote.db')}"

# engine = create_engine(
#     SQLALCHEMY_DATABASE_URL, connect_args={"check_same_thread": False}
# )


# SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)
# Base = declarative_base()


# def get_db():
#     db = SessionLocal()
#     try:
#         yield db
#     finally:
#         db.close()
