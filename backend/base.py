"""Shared SQLAlchemy metadata without creating a runtime database engine."""

from sqlalchemy.orm import declarative_base

Base = declarative_base()
