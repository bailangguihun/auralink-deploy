"""Negative cases independent of the Core checkout and the native PG16 job."""
import unittest

from community_archives import archive_schema_sql, archive_verify_sql


class ArchiveRenderer(unittest.TestCase):
    def test_missing_or_modified_core_migration(self):
        for raw in (b'', b'BEGIN;\nSELECT 1;\nCOMMIT;\n'):
            with self.subTest(raw=raw), self.assertRaisesRegex(ValueError, 'migration_digest'):
                archive_schema_sql(raw, 'a' * 32)

    def test_verify_requires_an_exact_operation_id(self):
        for operation in (None, '', 'A' * 32, 'a' * 32 + '\n', "'" * 32):
            with self.subTest(operation=operation), self.assertRaisesRegex(ValueError, 'operation'):
                archive_verify_sql(operation)

    def test_reconciliation_is_read_only_and_binds_the_receipt(self):
        operation = 'a' * 32
        sql = archive_verify_sql(operation).decode()
        self.assertTrue(sql.startswith('BEGIN READ ONLY;'))
        self.assertIn("operation_id='" + operation + "'", sql)
        self.assertNotIn('pg_advisory_xact_lock', sql)
        self.assertTrue(sql.endswith('COMMIT;\n'))
