"""Unpaywall 客户端（规格 04 第 3.4 节）。"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from urllib.parse import quote

from papernest.adapters.base import OaLocation, OaResult
from papernest.adapters.http import HttpClient
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.models import normalize_doi

BASE = "https://api.unpaywall.org/v2"


class UnpaywallApi:
    def __init__(self, http: HttpClient, contact_email: str = "") -> None:
        self._http = http
        self._email = contact_email

    def lookup(self, doi: str) -> OaResult | None:
        if not self._email:
            raise PaperNestError(
                ErrorCode.CREDENTIALS_MISSING,
                "在设置里填写联系邮箱后才能查询开放获取",
            )
        norm = normalize_doi(doi)
        if norm is None:
            return None
        res = self._http.get_json(
            f"{BASE}/{quote(norm, safe='/')}",
            {"email": self._email},
            cache_ttl=timedelta(days=7),
        )
        if res.status == 404 or not isinstance(res.data, dict):
            return None
        d: dict[str, Any] = res.data
        best = d.get("best_oa_location") or {}
        host = best.get("host_type")
        return OaResult(
            doi=norm,
            locations=_locations(d.get("oa_locations")),
            is_oa=bool(d.get("is_oa")),
            pdf_url=best.get("url_for_pdf") or None,
            landing_url=best.get("url") or None,
            license=best.get("license") or None,
            host_type=host if host in ("publisher", "repository") else None,
        )


def _locations(raw: Any) -> list[OaLocation]:
    """oa_locations → OaLocation；仓储在前、出版商在后，组内保持 Unpaywall 原顺序。"""
    if not isinstance(raw, list):
        return []
    out: list[OaLocation] = []
    for loc in raw:
        if not isinstance(loc, dict):
            continue
        host = loc.get("host_type")
        out.append(
            OaLocation(
                url=loc.get("url") or None,
                pdf_url=loc.get("url_for_pdf") or None,
                host_type=host if host in ("publisher", "repository") else None,
                version=loc.get("version") or None,
            )
        )
    # sorted 稳定：仓储（False）排在其余（True）之前
    return sorted(out, key=lambda x: x.host_type != "repository")
