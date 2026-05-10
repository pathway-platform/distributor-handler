from functools import lru_cache
from typing import Annotated

from fastapi import Depends

from app.config import Settings, get_settings
from app.services.distributor import DistributorService

SettingsDep = Annotated[Settings, Depends(get_settings)]


@lru_cache
def get_distributor_service() -> DistributorService:
    return DistributorService()


DistributorServiceDep = Annotated[DistributorService, Depends(get_distributor_service)]
