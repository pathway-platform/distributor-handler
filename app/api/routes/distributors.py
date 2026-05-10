from fastapi import APIRouter, HTTPException, status

from app.api.deps import DistributorServiceDep
from app.models.distributor import Distributor, DistributorCreate

router = APIRouter(prefix="/distributors", tags=["distributors"])


@router.get("", response_model=list[Distributor])
def list_distributors(service: DistributorServiceDep) -> list[Distributor]:
    return service.list()


@router.post("", response_model=Distributor, status_code=status.HTTP_201_CREATED)
def create_distributor(payload: DistributorCreate, service: DistributorServiceDep) -> Distributor:
    return service.create(payload)


@router.get("/{distributor_id}", response_model=Distributor)
def get_distributor(distributor_id: str, service: DistributorServiceDep) -> Distributor:
    found = service.get(distributor_id)
    if found is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Distributor not found")
    return found
