from __future__ import annotations

import pytest

from defdiff.extract import extract_module, module_name_for_path
from defdiff.model import Module
from defdiff.resolve import Index


def modules_from(files: dict[str, str]) -> list[Module]:
    out = []
    for path, source in files.items():
        name, is_package = module_name_for_path(path)
        out.append(extract_module(name, path, source, is_package=is_package))
    return out


def index_from(files: dict[str, str], *, strict: bool = False) -> Index:
    return Index(modules_from(files), strict=strict)


@pytest.fixture
def index_factory():
    return index_from
