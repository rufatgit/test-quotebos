# pydantic models here
from pydantic import BaseModel, EmailStr, field_validator
from typing import Optional, List

# this model is used for data validation


class Quote(BaseModel):
    quote: str
    author: str


class DisplayQuote(BaseModel):
    id: int
    quote: str
    author: Optional[str] = None
    author_id: Optional[int] = None

    class Config:
        from_attributes = True

    @classmethod
    def from_orm(cls, obj):
        return cls(
            id=obj.id,
            quote=obj.quote,
            author=obj.author_obj.name if obj.author_obj else None,
            author_id=obj.author_obj.id if obj.author_obj else None,
        )


class Author(BaseModel):
    name: str
    image_url: Optional[str] = None
    bio: Optional[str] = None
    born: Optional[str] = None
    died: Optional[str] = None
    profession: Optional[str] = None


class DisplayAuthor(BaseModel):
    id: int
    name: str
    image_url: Optional[str] = None
    bio: Optional[str] = None
    born: Optional[str] = None
    died: Optional[str] = None
    profession: Optional[str] = None

    class Config:
        from_attributes = True


class Collection(BaseModel):
    title: str
    description: Optional[str] = None


class DisplayCollection(BaseModel):
    id: int
    title: str
    description: Optional[str] = None

    class Config:
        from_attributes = True


class DisplayCollectionWithQuotes(BaseModel):
    id: int
    title: str
    description: Optional[str] = None
    quotes: List[DisplayQuote] = []

    class Config:
        from_attributes = True


class UserCreate(BaseModel):
    email: EmailStr
    password: str

    @field_validator("email")
    @classmethod
    def limit_email_length(cls, value):
        normalized = str(value).strip().casefold()
        if not normalized or len(normalized) > 254:
            raise ValueError("Email address is invalid")
        return normalized

    @field_validator("password")
    @classmethod
    def validate_password(cls, value):
        import auth

        auth.validate_new_password(value)
        return value


class UserLogin(BaseModel):
    email: str
    password: str


class DisplayUser(BaseModel):
    id: int
    email: str
    role: str

    class Config:
        from_attributes = True


class SignupResult(BaseModel):
    message: str


class CsrfToken(BaseModel):
    csrf_token: str
