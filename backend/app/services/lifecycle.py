"""Data lifecycle: tenant erasure (GDPR), dataset deletion with storage cleanup."""

from __future__ import annotations

import uuid

from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.models import Dataset, Organization
from app.observability import log
from app.storage import get_storage


def org_prefix(org_id: uuid.UUID | str) -> str:
    return f"orgs/{org_id}"


def delete_dataset_files(org_id: uuid.UUID | str, dataset_id: uuid.UUID | str) -> None:
    try:
        get_storage().delete_prefix(f"{org_prefix(org_id)}/datasets/{dataset_id}")
    except Exception as e:  # noqa: BLE001
        log.error("storage_delete_failed", error=str(e), dataset_id=str(dataset_id))


def delete_dataset(db: Session, ds: Dataset) -> None:
    delete_dataset_files(ds.org_id, ds.id)
    db.delete(ds)


def delete_org_data(db: Session, org_id: uuid.UUID) -> None:
    """Erase all tenant data: object storage (uploads, parquet, exports) then all DB rows (cascade).
    Audit log rows are retained (append-only, no content) as required for compliance."""
    try:
        get_storage().delete_prefix(org_prefix(org_id))
    except Exception as e:  # noqa: BLE001
        log.error("storage_delete_failed", error=str(e), org_id=str(org_id))
    db.execute(delete(Organization).where(Organization.id == org_id))
