"""Tests of the shared page-size rule (``archon_search/services/list_limits.py``)."""
from __future__ import annotations

import pytest

from archon_search.services.list_limits import check_list_limit
from archon_search.services.service_error import ServiceError, ServiceErrorKind


def test_checkListLimit_acceptsBoundsOnly() -> None:
    check_list_limit(1)
    check_list_limit(200)
    for limit in (0, 201):
        with pytest.raises(ServiceError) as caught:
            check_list_limit(limit)
        assert caught.value.kind is ServiceErrorKind.VALIDATION
        assert caught.value.detail == "limit must be between 1 and 200"
