from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.orm import Session

from app.db.dependencies import get_session
from app.skill_catalog.repository import SkillCatalogRepository
from app.skill_catalog.schemas import (
    CatalogInstallRead,
    SkillDetailRead,
    SkillPackageRead,
    SkillSummaryRead,
)
from app.skill_catalog.service import SkillCatalogService
from app.skills import registry
from app.skills.registry import UnknownSkillPackageError


router = APIRouter(prefix="/skills", tags=["skills"])
SessionDependency = Annotated[Session, Depends(get_session)]


def get_service(session: SessionDependency) -> SkillCatalogService:
    return SkillCatalogService(SkillCatalogRepository(session))


ServiceDependency = Annotated[SkillCatalogService, Depends(get_service)]


@router.get("/catalog/packages", response_model=list[SkillPackageRead])
def list_packages(service: ServiceDependency):
    """列出所有已注册能力包（无论是否已安装到当前库）。"""
    return service.list_packages()


@router.post(
    "/catalog/onu-registration-dual-wan/install-draft",
    response_model=CatalogInstallRead,
)
def install_draft(service: ServiceDependency, response: Response):
    """旧端点：保持路径、状态码与响应体不变。"""
    return _install(service, response, registry.LEGACY_SKILL_CODE)


@router.post("/catalog/{skill_code}/install-draft", response_model=CatalogInstallRead)
def install_draft_by_code(skill_code: str, service: ServiceDependency, response: Response):
    """通用安装端点：skill_code 或 slug 均可。新增能力包无需再改路由。"""
    return _install(service, response, skill_code)


def _install(service: SkillCatalogService, response: Response, target: str) -> CatalogInstallRead:
    try:
        result = service.install_draft(target)
    except UnknownSkillPackageError:
        raise HTTPException(404, f"Unknown skill package: {target}") from None
    response.status_code = status.HTTP_201_CREATED if result.created else status.HTTP_200_OK
    return result


@router.get("", response_model=list[SkillSummaryRead])
def list_skills(service: ServiceDependency):
    return service.list()


@router.get("/{skill_id}", response_model=SkillDetailRead)
def get_skill(skill_id: str, service: ServiceDependency):
    return service.get(skill_id)
