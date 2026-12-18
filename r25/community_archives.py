"""Render the separate archive add-on for a drained Community schema 3.

The caller owns the lease, backup, operation ID and SQL execution. Never run
this at startup or retry a lost reply. Reconcile the original operation first.
"""
import re

from community_host import sha
from community_migration import DATABASE, MIGRATOR, REFERENCE_SHA, RUNTIME
from r25_storage import must


ARCHIVE_SHA = '7144bcae2f930f2672b4e8f2f4641d67b36e7184a66dd04f66bed22dfd38cae3'
TABLE = 'community.v2_expert_archives'
SEQUENCE = TABLE + '_id_seq'
RECEIPT = 'community.archive_publication_receipt'

# Compute under the same fixed search_path on both sides of a lost reply.
# Object IDs and table data deliberately do not form part of the definition.
SHAPE_SQL = f"""SELECT encode(sha256(convert_to(jsonb_build_array(
  (SELECT jsonb_agg(jsonb_build_array(attname, format_type(atttypid,atttypmod),
          attnotnull,attidentity,pg_get_expr(adbin,adrelid)) ORDER BY attnum)
   FROM pg_attribute LEFT JOIN pg_attrdef ON attrelid=adrelid AND attnum=adnum
   WHERE attrelid='{TABLE}'::regclass AND attnum>0 AND NOT attisdropped),
  (SELECT jsonb_agg(jsonb_build_array(conname,pg_get_constraintdef(oid),convalidated) ORDER BY conname)
   FROM pg_constraint WHERE conrelid='{TABLE}'::regclass),
  (SELECT jsonb_agg(jsonb_build_array(pg_get_indexdef(indexrelid),indisvalid,indisready)
                    ORDER BY pg_get_indexdef(indexrelid) COLLATE "C")
   FROM pg_index WHERE indrelid='{TABLE}'::regclass)
)::text,'UTF8')),'hex')"""


def _begin(*, read_only):
    mode = ' READ ONLY' if read_only else ''
    lock = '' if read_only else 'PERFORM pg_advisory_xact_lock(194717,3);'
    return f"""BEGIN{mode};
SET LOCAL lock_timeout='5s';
SET LOCAL statement_timeout='30s';
SET LOCAL search_path=pg_catalog;
SET LOCAL ROLE {MIGRATOR};
DO $guard$ BEGIN
  {lock}
  IF current_database() <> '{DATABASE}' OR
     (SELECT array_agg(version ORDER BY version) FROM community.schema_version)
        IS DISTINCT FROM ARRAY[1,2,3] OR
     (SELECT count(*) FROM community.reference_publication_receipt) <> 1 OR
     NOT EXISTS (SELECT FROM community.reference_publication_receipt
                 WHERE migration_sha256='{REFERENCE_SHA}' AND schema_version=3) OR
     NOT has_schema_privilege('{RUNTIME}', 'community', 'USAGE') OR
     has_schema_privilege('{RUNTIME}', 'community', 'CREATE')
  THEN RAISE EXCEPTION 'Expected the reviewed Community schema 3 and runtime role'; END IF;
END $guard$;
"""


def _verify(operation):
    must(isinstance(operation, str) and re.fullmatch('[a-f0-9]{32}', operation),
         'community_archive_operation')
    return f"""DO $verify$ BEGIN
  IF (SELECT count(*) FROM {RECEIPT}) <> 1 OR
     NOT EXISTS (SELECT FROM {RECEIPT} WHERE operation_id='{operation}'
                 AND migration_sha256='{ARCHIVE_SHA}' AND shape_sha256=({SHAPE_SQL})) OR
     pg_get_serial_sequence('{TABLE}', 'id')::regclass IS DISTINCT FROM '{SEQUENCE}'::regclass OR
     EXISTS (SELECT FROM pg_class WHERE oid IN ('{TABLE}'::regclass,'{SEQUENCE}'::regclass,'{RECEIPT}'::regclass)
             AND (relowner <> '{MIGRATOR}'::regrole OR relrowsecurity OR relforcerowsecurity)) OR
     has_any_column_privilege(0::oid, '{TABLE}', 'SELECT,INSERT,UPDATE,REFERENCES') OR
     has_sequence_privilege(0::oid, '{SEQUENCE}', 'USAGE') OR
     NOT has_table_privilege('{RUNTIME}', '{TABLE}', 'SELECT') OR
     NOT has_table_privilege('{RUNTIME}', '{TABLE}', 'INSERT') OR
     NOT has_table_privilege('{RUNTIME}', '{TABLE}', 'UPDATE') OR
     has_table_privilege('{RUNTIME}', '{TABLE}', 'DELETE,TRUNCATE,TRIGGER') OR
     has_any_column_privilege('{RUNTIME}', '{TABLE}',
         'REFERENCES,SELECT WITH GRANT OPTION,INSERT WITH GRANT OPTION,UPDATE WITH GRANT OPTION') OR
     NOT has_sequence_privilege('{RUNTIME}', '{SEQUENCE}', 'USAGE') OR
     has_sequence_privilege('{RUNTIME}', '{SEQUENCE}', 'SELECT,UPDATE,USAGE WITH GRANT OPTION') OR
     has_any_column_privilege('{RUNTIME}', '{RECEIPT}', 'SELECT,INSERT,UPDATE,REFERENCES') OR
     has_table_privilege('{RUNTIME}', '{RECEIPT}', 'DELETE,TRUNCATE,TRIGGER')
  THEN RAISE EXCEPTION 'Archive operation or runtime grants differ'; END IF;
END $verify$;
"""


def archive_schema_sql(migration, operation):
    """Render a single forward transaction. Never adopt pre-existing objects."""
    must(sha(migration) == ARCHIVE_SHA, 'community_reviewed_archive_migration_digest')
    # 004 is independently executable. Bind its reviewed DDL to grants and a
    # receipt in the same transaction, rejecting even a same-name index.
    verify = _verify(operation)
    body = migration.decode().split('BEGIN;\n', 1)[1].rsplit('COMMIT;', 1)[0]
    body = body.replace('IF NOT EXISTS ', '')
    grants = f"""CREATE TABLE {RECEIPT} (
  operation_id char(32) PRIMARY KEY, migration_sha256 char(64) NOT NULL, shape_sha256 char(64) NOT NULL
);
INSERT INTO {RECEIPT} VALUES ('{operation}', '{ARCHIVE_SHA}', ({SHAPE_SQL}));
REVOKE ALL ON TABLE {TABLE}, {RECEIPT} FROM PUBLIC, {RUNTIME};
REVOKE ALL ON SEQUENCE {SEQUENCE} FROM PUBLIC, {RUNTIME};
GRANT SELECT, INSERT, UPDATE ON TABLE {TABLE} TO {RUNTIME};
GRANT USAGE ON SEQUENCE {SEQUENCE} TO {RUNTIME};
"""
    return (_begin(read_only=False) + body + grants + verify + 'COMMIT;\n').encode()


def archive_verify_sql(operation):
    """Fail closed on missing, mismatched or ambiguous evidence, without DDL."""
    return (_begin(read_only=True) + _verify(operation) + 'COMMIT;\n').encode()
