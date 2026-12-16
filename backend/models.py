from sqlalchemy import Column, Integer, String, ForeignKey, Table, BigInteger, Index, DateTime
from base import Base
from sqlalchemy.orm import relationship

# this model file is used for creating table inside of database

quote_collection = Table(
    "quote_collection",
    Base.metadata,
    Column("quote_id", Integer, ForeignKey("Quote.id")),
    Column("collection_id", Integer, ForeignKey("Collection.id")),
)


class Quote(Base):
    __tablename__ = "Quote"
    id = Column(Integer, primary_key=True, index=True)
    quote = Column(String)
    # author = Column(String)
    author_id = Column(Integer, ForeignKey("Author.id"), nullable=True)
    author_obj = relationship("Author", back_populates="quotes")
    collections = relationship(
        "Collection", secondary=quote_collection, back_populates="quotes"
    )


class Collection(Base):
    __tablename__ = "Collection"
    id = Column(Integer, primary_key=True, index=True)
    title = Column(String, unique=True, index=True)
    description = Column(String, nullable=True)

    quotes = relationship(
        "Quote", secondary=quote_collection, back_populates="collections"
    )


class Author(Base):
    __tablename__ = "Author"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, unique=True, index=True)
    image_url = Column(String, nullable=True)
    bio = Column(String, nullable=True)
    born = Column(String, nullable=True)
    died = Column(String, nullable=True)
    profession = Column(String, nullable=True)
    image_credit = Column(String, nullable=True)
    image_license = Column(String, nullable=True)
    image_source_url = Column(String, nullable=True)
    quotes = relationship("Quote", back_populates="author_obj")


class User(Base):
    __tablename__ = "User"
    id = Column(Integer, primary_key=True, index=True)
    email = Column(String, unique=True, index=True)
    hashed_password = Column(String)
    role = Column(String, nullable=False, server_default="user")


class AuthRateLimit(Base):
    __tablename__ = "auth_rate_limits"
    scope = Column(String(16), primary_key=True)
    key_hash = Column(String(64), primary_key=True)
    window_started_at = Column(BigInteger, nullable=False)
    attempts = Column(Integer, nullable=False)
    blocked_until = Column(BigInteger, nullable=True)
    expires_at = Column(BigInteger, nullable=False)

    __table_args__ = (Index("ix_auth_rate_limits_expires_at", "expires_at"),)


class AuthSession(Base):
    __tablename__ = "auth_sessions"
    token_hash = Column(String(64), primary_key=True)
    user_id = Column(Integer, ForeignKey("User.id", ondelete="CASCADE"), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False)
    last_activity_at = Column(DateTime(timezone=True), nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    revoked_at = Column(DateTime(timezone=True), nullable=True)
    csrf_token_hash = Column(String(64), nullable=False)

    __table_args__ = (
        Index("ix_auth_sessions_user_id", "user_id"),
        Index("ix_auth_sessions_expires_at", "expires_at"),
        Index("ix_auth_sessions_activity", "last_activity_at"),
        Index("ix_auth_sessions_active_user", "user_id", "revoked_at", "expires_at"),
    )
