from fastapi import APIRouter, Depends

from app.deps import get_current_client
from app.models import Client
from app.schemas import MeResponse
from app.services.serialization import to_me_response

router = APIRouter(tags=["Client"])


@router.get("/me", response_model=MeResponse)
def get_me(client: Client = Depends(get_current_client)) -> MeResponse:
    return to_me_response(client)
