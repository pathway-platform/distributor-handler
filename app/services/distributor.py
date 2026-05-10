from uuid import uuid4

from app.models.distributor import Distributor, DistributorCreate


class DistributorService:
    def __init__(self) -> None:
        self._store: dict[str, Distributor] = {}

    def list(self) -> list[Distributor]:
        return list(self._store.values())

    def get(self, distributor_id: str) -> Distributor | None:
        return self._store.get(distributor_id)

    def create(self, payload: DistributorCreate) -> Distributor:
        distributor = Distributor(id=str(uuid4()), **payload.model_dump())
        self._store[distributor.id] = distributor
        return distributor
