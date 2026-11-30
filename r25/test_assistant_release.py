"""Focused guards; actual PostgreSQL rehearsal is retained outside Git in S4."""
import copy
import hashlib
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import assistant_release as ar
import assistant_runtime_overlay as overlay
import ai_release_candidate as ai
from publisher_transaction import Refused
from r25_storage import R25Storage, StorageRefused
import upgrade_assistant_controller as uc


class AssistantGuards(unittest.TestCase):
    def test_fixed_migrations_reject_rebound_tampering(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);entries=[]
            for i,(name,digest) in enumerate(ar.MIGRATION_SHA256.items(),1):
                p=root/name;p.write_text('-- attacker changed source and rebound its own manifest\n')
                entries.append({'version':f'V{i:03}','name':name,'path':str(p),'sha256':ar.sha(p.read_bytes())})
            with self.assertRaisesRegex(ar.Refused,'unreviewed_migration_bytes'):
                ar.migration_inventory(entries)

    def test_unknown_schema_is_not_permitted_range(self):
        self.assertEqual(ar.PREFIX_LENGTHS,(13,15,16))
        self.assertEqual(len(ar.MIGRATION_SHA256),16)
        self.assertEqual(ar.MIGRATION_SHA256['V014__assistant_records.sql'],'7f073ba6c5504e2aeb60b210474c27be81733ff34617ba81b82bfed4eb9b5bcd')
        self.assertEqual(ar.MIGRATION_SHA256['V015__assistant_execution.sql'],'f4f53364d20a6e62c97de9978755944e238dd24600f7da0904b822bea4ba9685')

    def test_v018_requires_pinned_bytes_and_matching_physical_constraint(self):
        migrations = [*ar.MIGRATION_SHA256.items(), *ar.MIGRATION_EXTENSIONS[:2]]
        entries = [{'version':name[:4], 'name':name, 'sha256':digest, 'path':'/fixture/'+name}
                   for name, digest in migrations]
        ledger = [{key:entry[key] for key in ('version','sha256')} for entry in entries]
        studio = '{"columns":[{"type":"timestamp without time zone","nullable":"YES","default":null}],"indexes":[{"definition":"CREATE INDEX idx_creations_visible_history ON public.creations USING btree (user_id, created_at DESC, public_id DESC) WHERE (history_deleted_at IS NULL)","valid":true,"ready":true}]}'

        class Database:
            def __init__(self, versions, constraint):
                self.versions = versions
                self.constraint = constraint

            def ledger(self):
                return ledger[:self.versions]

            def query(self, sql):
                return ar.json.dumps([self.constraint]) if sql == ar.WEB_CITATION_CONSTRAINT_SQL else studio

        with patch.object(ar,'regular') as regular:
            self.assertEqual(len(ar.inspect_schema(Database(17,ar.ARTWORK_DOCUMENT_CONSTRAINT),entries)['versions']),17)
            self.assertEqual(len(ar.inspect_schema(Database(18,ar.WEB_CITATION_CONSTRAINT),entries)['versions']),18)
            regular.assert_any_call('/fixture/'+ar.WEB_CITATION_MIGRATION[0],ar.WEB_CITATION_MIGRATION[1])
            with self.assertRaisesRegex(ar.Refused,'web_citation_physical_schema_conflict'):
                ar.inspect_schema(Database(18,ar.ARTWORK_DOCUMENT_CONSTRAINT),entries)
            with self.assertRaisesRegex(ar.Refused,'assistant_unsupported_schema'):
                ar.inspect_schema(Database(16,ar.ARTWORK_DOCUMENT_CONSTRAINT),entries)
            entries[-1]['sha256'] = 'f'*64
            with self.assertRaisesRegex(ar.Refused,'assistant_unreviewed_migration_bytes'):
                ar.migration_inventory(entries)

    def test_catalog_admin_accepts_v017_and_v018_prefixes_and_checks_physical_schema(self):
        target = ('V019__catalog_admin.sql', 'cccee1bc3ed7336c2ee5be933a2c60d626afa4936aa82e9bd5959bd7f811c8a6')
        migrations = [*ar.MIGRATION_SHA256.items(), *ar.MIGRATION_EXTENSIONS[:2], target]
        entries = [{'version':name[:4], 'name':name, 'sha256':digest, 'path':'/fixture/'+name}
                   for name, digest in migrations]
        ledger = [{key:entry[key] for key in ('version','sha256')} for entry in entries]
        studio = {
            'columns': [{'type':'timestamp without time zone','nullable':'YES','default':None}],
            'indexes': [{'definition':'CREATE INDEX idx_creations_visible_history ON public.creations USING btree (user_id, created_at DESC, public_id DESC) WHERE (history_deleted_at IS NULL)',
                         'valid':True,'ready':True}],
        }
        tables = ['catalog_admin_audit', 'catalog_admin_imports', 'catalog_admin_mappings',
                  'catalog_admin_import_files', 'catalog_admin_import_choices',
                  'catalog_admin_publications', 'catalog_admin_published_rows']
        indexes = [
            ('catalog_admin_audit_actor_idx', 'catalog_admin_audit', 'actor_id'),
            ('catalog_admin_imports_created_by_idx', 'catalog_admin_imports', 'created_by'),
            ('catalog_admin_import_choices_file_idx', 'catalog_admin_import_choices', 'import_id, logical_path'),
            ('catalog_admin_published_rows_receipt_idx', 'catalog_admin_published_rows', 'import_id, request_id'),
        ]
        relations = {
            **{name: {'kind':'r','definition':None,'valid':None,'ready':None} for name in tables},
            **{name: {'kind':'i','definition':f'CREATE INDEX {name} ON public.{table} USING btree ({columns})',
                      'valid':True,'ready':True} for name,table,columns in indexes},
        }

        class Database:
            def __init__(self, version, observed, citation=None):
                self.version = version
                self.observed = observed
                self.citation = citation or (ar.WEB_CITATION_CONSTRAINT if version >= 18 else ar.ARTWORK_DOCUMENT_CONSTRAINT)

            def ledger(self):
                return ledger[:self.version]

            def query(self, sql):
                if sql == ar.WEB_CITATION_CONSTRAINT_SQL:
                    return ar.json.dumps([self.citation])
                if sql == ar.CATALOG_ADMIN_SCHEMA_SQL:
                    return ar.json.dumps(self.observed)
                return ar.json.dumps(studio)

        with patch.object(ar, 'regular') as regular:
            for version in (17, 18, 19):
                observed = relations if version == 19 else {}
                with self.subTest(version=version):
                    self.assertEqual(len(ar.inspect_schema(Database(version, observed), entries)['versions']), version)
            regular.assert_any_call('/fixture/'+target[0], target[1])
            with self.assertRaisesRegex(ar.Refused, 'assistant_unsupported_schema'):
                ar.inspect_schema(Database(16, {}), entries)
            with self.assertRaisesRegex(ar.Refused, 'web_citation_physical_schema_conflict'):
                ar.inspect_schema(Database(19, relations, ar.ARTWORK_DOCUMENT_CONSTRAINT), entries)
            with self.assertRaisesRegex(ar.Refused, 'catalog_admin_physical_schema_conflict'):
                ar.inspect_schema(Database(19, {key:value for key,value in relations.items() if key!=tables[0]}), entries)
            with self.assertRaisesRegex(ar.Refused, 'catalog_admin_physical_schema_conflict'):
                ar.inspect_schema(Database(18, relations), entries)
            entries[-1]['sha256'] = 'f'*64
            with self.assertRaisesRegex(ar.Refused, 'assistant_unreviewed_migration_bytes'):
                ar.migration_inventory(entries)

    def test_private_namespace_permissions_and_foreign_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);os.chmod(root,0o700)
            marker=root/'.assistant-attachments-v1';marker.write_bytes(b'ArtLIVE Assistant private attachments v1\n');marker.chmod(0o600)
            image=root/('a'*8+'-'+'a'*4+'-'+'a'*4+'-'+'a'*4+'-'+'a'*12+'.blob');image.write_bytes(b'private fixture');image.chmod(0o600)
            self.assertEqual(len(ar.file_inventory(root)),2)
            image.chmod(0o644)
            with self.assertRaisesRegex(ar.Refused,'permissions'):ar.file_inventory(root)
            image.chmod(0o600);(root/'catalog.jpg').write_bytes(b'not owned')
            with self.assertRaisesRegex(ar.Refused,'unowned'):ar.file_inventory(root)

    def test_controller_rejects_v1_impersonation(self):
        plan={'schema':uc.SCHEMA,'from_policy_schema':'R25_CORE_EQUIVALENT_PAYLOAD_POLICY_V1','deploy':{},'current_release':{},'next_owner':'c5ea','controller_owner':[os.getuid(),os.getgid()],'private_owner':[os.getuid(),os.getgid()],'files':{},'operational':{},'review_evidence_sha256':'a'*64}
        with self.assertRaisesRegex(Refused,'installed_v2'):uc.validate(plan)

    def test_real_descriptor_removal_preserves_unknown_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);root.chmod(0o700)
            storage=R25Storage([str(root)],owner_uid=os.getuid(),owner_gid=os.getgid())
            p=root/'new.py';p.write_bytes(b'approved');p.chmod(0o600)
            with self.assertRaises(StorageRefused):storage.remove_bound_file(p,'0'*64,expected_owner=(os.getuid(),os.getgid()))
            self.assertEqual(p.read_bytes(),b'approved')
            storage.remove_bound_file(p,ar.sha(b'approved'),expected_owner=(os.getuid(),os.getgid()))
            self.assertFalse(p.exists())

    def test_real_descriptor_empty_directory_refuses_untracked_child(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);root.chmod(0o700);child=root/'assistant';child.mkdir(mode=0o700)
            storage=R25Storage([str(root)],owner_uid=os.getuid(),owner_gid=os.getgid())
            (child/'foreign').write_bytes(b'keep')
            with self.assertRaises(StorageRefused):storage.remove_empty_directory(child,expected_owner=(os.getuid(),os.getgid()))
            self.assertTrue((child/'foreign').exists())


class SourceInventory(unittest.TestCase):
    def test_both_exact_versions_roundtrip_without_repo_alias(self):
        for schema,paths,repo in ((ai.SCHEMA,ai.SOURCE_PATHS,ai.REPOSITORY),(ai.ASSISTANT_SCHEMA,ai.ASSISTANT_PATHS,ai.CURRENT_REPOSITORY)):
            source={p:b'# synthetic source\n' for p in paths}
            identity=ai.provenance(repo,ai.REF,'a'*40,'42','1',schema)
            manifest,blob=ai.build(source,identity,schema)
            self.assertEqual(len(ai.verify(manifest,blob,'a'*40,'42','1')['files']),len(paths))
            bad=copy.deepcopy(manifest);bad['repository']='foreign/auralink-ai-service'
            with self.assertRaises(ai.InvalidCandidate):ai.verify(bad,blob,'a'*40,'42','1')
        with self.assertRaises(ai.InvalidCandidate):ai.build({p:b'# fixture\n' for p in ai.ASSISTANT_PATHS},ai.provenance(ai.REPOSITORY,ai.REF,'a'*40,'42','1'))

    def test_wrapper_only_forwards_two_refs_preserves_critic(self):
        before=(Path(__file__).parent/'fixtures/r25-private-critic-env-policy-v2.py.snapshot').read_bytes()
        after=overlay.render(before);scope={};exec(compile(after,'synthetic-trusted-wrapper','exec'),scope)
        values={'QWEN_API_KEY':'synthetic-private-key-not-used','QWEN_BASE_URL':'https://example.invalid/compatible-mode/v1','QWEN_MODEL':'reviewed-model'}
        baseline=scope['child_environment'](values,'synthetic-token','configured-provider')
        with_refs=scope['child_environment']({**values,'AURALINK_ASSISTANT_CONFIG_FILE':'/private/assistant.json','AURALINK_ASSISTANT_INTERNAL_TOKEN_FILE':'/private/assistant-token','PORT':'9999'},'synthetic-token','configured-provider')
        self.assertEqual({k:v for k,v in with_refs.items() if not k.startswith('AURALINK_ASSISTANT_')},baseline)
        self.assertEqual(with_refs['AURALINK_ASSISTANT_CONFIG_FILE'],'/private/assistant.json')
        malformed=scope['child_environment']({**values,'AURALINK_ASSISTANT_CONFIG_FILE':'relative/malformed'},'synthetic-token','configured-provider')
        self.assertEqual(malformed,baseline)
        with self.assertRaisesRegex(ValueError,'baseline_hash'):overlay.render(before+b'# drift')

if __name__=='__main__':unittest.main()
