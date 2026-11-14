"""Unpaywall 客户端（规格 04 第 3.4 节）。"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from urllib.parse import quote

from papernest.adapters.base import OaResult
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
            is_oa=bool(d.get("is_oa")),
            pdf_url=best.get("url_for_pdf") or None,
            landing_url=best.get("url") or None,
            license=best.get("license") or None,
            host_type=host if host in ("publisher", "repository") else None,
        )
