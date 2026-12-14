"""audit log is append-only; extra indexes

Revision ID: 0002
Revises: 0001
"""
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
    CREATE OR REPLACE FUNCTION audit_logs_immutable() RETURNS trigger AS $$
    BEGIN
      RAISE EXCEPTION 'audit_logs is append-only';
    END;
    $$ LANGUAGE plpgsql;
    """)
    op.execute("""
    CREATE TRIGGER audit_logs_no_update BEFORE UPDATE OR DELETE ON audit_logs
    FOR EACH ROW EXECUTE FUNCTION audit_logs_immutable();
    """)
    op.create_index("ix_audit_logs_org_created", "audit_logs", ["org_id", "created_at"])
    op.create_index("ix_dataset_versions_ds_num", "dataset_versions", ["dataset_id", "version_number"])
    op.create_index("ix_notification_deliveries_org_created", "notification_deliveries", ["org_id", "created_at"])
    op.create_index("ix_share_access_logs_share_at", "share_access_logs", ["share_id", "accessed_at"])


def downgrade() -> None:
    op.drop_index("ix_share_access_logs_share_at")
    op.drop_index("ix_notification_deliveries_org_created")
    op.drop_index("ix_dataset_versions_ds_num")
    op.drop_index("ix_audit_logs_org_created")
    op.execute("DROP TRIGGER IF EXISTS audit_logs_no_update ON audit_logs")
    op.execute("DROP FUNCTION IF EXISTS audit_logs_immutable()")
