from pydantic import BaseModel, EmailStr, Field


class DistributorBase(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    email: EmailStr
    region: str | None = None


class DistributorCreate(DistributorBase):
    pass


class Distributor(DistributorBase):
    id: str
