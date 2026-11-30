"""能力包注册表：按 skill_code / slug 解析，替掉三层硬编码的单件 CATALOG。

同仓库可插拔包只需在 ``app/skills/<包名>/__init__.py`` 里调用 ``register(...)``，
并在 ``app/skills/__init__.py`` 导入一次；主线代码一律通过本模块解析。
"""

from __future__ import annotations

from app.skills.contract import SkillPackage, definition_hash


LEGACY_SKILL_CODE = "ONU_REGISTRATION_DUAL_WAN_CONNECTIVITY"

_REGISTRY: dict[str, SkillPackage] = {}
_ALIASES: dict[str, str] = {}


class UnknownSkillPackageError(LookupError):
    pass


class DuplicateSkillPackageError(ValueError):
    pass


def register(package: SkillPackage, *, aliases: tuple[str, ...] = ()) -> SkillPackage:
    if not isinstance(package, SkillPackage):
        raise TypeError("Only SkillPackage instances can be registered")
    code = package.definition.skill_code
    if not code or not package.meta.slug:
        raise ValueError("skill_code and slug are required")
    if code in _REGISTRY:
        raise DuplicateSkillPackageError(f"Skill package already registered: {code}")
    _REGISTRY[code] = package
    _ALIASES[code.casefold()] = code
    for alias in (package.meta.slug, code.replace("_", "-"), *aliases):
        key = str(alias).casefold()
        existing = _ALIASES.get(key)
        if existing is not None and existing != code:
            raise DuplicateSkillPackageError(f"Skill alias already registered: {alias}")
        _ALIASES[key] = code
    return package


def get(code_or_slug: str) -> SkillPackage:
    code = _ALIASES.get(str(code_or_slug).casefold())
    if code is None:
        raise UnknownSkillPackageError(f"Unknown skill package: {code_or_slug}")
    return _REGISTRY[code]


def try_get(code_or_slug: str, default: SkillPackage | None = None) -> SkillPackage | None:
    """DB 里可能存在历史/手工写入的 TestSkill；读取详情时不应因此 500。"""
    try:
        return get(code_or_slug)
    except UnknownSkillPackageError:
        return default


def default_package() -> SkillPackage:
    """兼容入口：旧代码未显式指定包时，回落到唯一的原始大 Skill。"""
    return get(LEGACY_SKILL_CODE)


def list_packages() -> tuple[SkillPackage, ...]:
    return tuple(_REGISTRY[code] for code in sorted(_REGISTRY))


def plugin_codes() -> tuple[str, ...]:
    return tuple(sorted({package.meta.plugin_code for package in _REGISTRY.values()}))


__all__ = [
    "LEGACY_SKILL_CODE",
    "DuplicateSkillPackageError",
    "UnknownSkillPackageError",
    "default_package",
    "definition_hash",
    "get",
    "list_packages",
    "plugin_codes",
    "register",
    "try_get",
]
