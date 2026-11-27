from __future__ import annotations

from fastapi import APIRouter

from papernest.interfaces.api.deps import CtxDep
from papernest.services import doctor as doctor_service
from papernest.services.doctor import DoctorReport

router = APIRouter(tags=["doctor"])


@router.get("/doctor", response_model=DoctorReport)
def doctor(ctx: CtxDep) -> DoctorReport:
    return doctor_service.check(ctx)
