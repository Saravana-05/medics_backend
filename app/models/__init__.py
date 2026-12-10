from importlib import import_module

from app.models.personnel import DesignationHistory, QualificationHistory, StaffProfile


_CATALOG_MODELS = {
    "Drug": "drug",
    "Service": "service",
    "LabTestGroup": "lab_test_group",
    "LabTestGroupItem": "lab_test_group",
}

__all__ = [
    "Drug", "Service", "LabTestGroup", "LabTestGroupItem",
    "StaffProfile", "DesignationHistory", "QualificationHistory",
]


def __getattr__(name):
    # PostgreSQL settings are needed only when loading the legacy catalog models.
    if name not in _CATALOG_MODELS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    model = getattr(import_module(f"{__name__}.{_CATALOG_MODELS[name]}"), name)
    globals()[name] = model
    return model
