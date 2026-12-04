from copy import deepcopy
from contextlib import ExitStack
from hashlib import sha256
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import core_release_guard as guard
import assistant_release as ar
import assistant_rollout_controller as controller
import assistant_rollout_binding as binding


class SuccessorPolicyTests(unittest.TestCase):
    def setUp(self):
        self.old = {
            'schema': guard.BUSINESS_POLICY_SCHEMA,
            'controllers': {'core_release_guard.py': 'a' * 64, 'lifecycle_adapter.py': 'e' * 64},
            'runtime_modules': {'core_release_guard.py': 'a' * 64, 'vmm_controller.py': 'b' * 64},
            'upgrade': {
                'candidate': {'commit_sha': 'a' * 40, 'artifact_sha256': 'a' * 64, 'payload_fingerprint': 'b' * 64},
                'core_followup': {'schema': guard.ASSISTANT_ILLUSTRATION_CORE_SCHEMA},
                'assistant': {'artifacts': {'core': {}, 'deploy': {}, 'ai': {'sha256': 'e' * 64}}, 'migrations': []},
                'configuration': {'before_sha256': 'c' * 64, 'after_sha256': 'c' * 64},
                'compatibility': {'ledger': []},
            },
        }
        self.candidate = {
            'repository': 'bailangguihun/auralink-core-api', 'commit_sha': 'd' * 40,
            'artifact_sha256': 'd' * 64, 'payload_fingerprint': 'e' * 64,
            'artifact_bytes': 7000, 'github_run_id': '11', 'github_run_attempt': '1',
        }
        self.plan = {
            'current_release': {'commit_sha': 'a' * 40, 'artifact_sha256': 'a' * 64, 'accepted_record_sha256': 'c' * 64},
            'files': {'core_release_guard.py': {'after_sha256': 'f' * 64}},
            'operational': {'policy': {'before_sha256': '3' * 64}, 'guard': {'after_sha256': 'f' * 64}},
            'deploy': {'repository': 'bailangguihun/auralink-deploy', 'commit': 'b' * 40, 'archive_sha256': 'c' * 64},
            'review_evidence_sha256': 'd' * 64,
            'successor': {'candidate': self.candidate, 'web': {'commit_sha': 'c' * 40}},
        }

    def test_derives_policy_without_mutating_predecessor(self):
        before = deepcopy(self.old)
        value = guard.render_assistant_rollout_successor_policy(self.old, self.plan)
        self.assertEqual(self.old, before)
        self.assertTrue(guard.is_assistant_rollout_successor(value))
        self.assertEqual(value['upgrade']['candidate'], self.candidate)
        self.assertEqual(value['upgrade']['baseline_release'], self.plan['current_release'])
        self.assertEqual(value['upgrade']['compatibility'], before['upgrade']['compatibility'])
        self.assertEqual(value['upgrade']['configuration'], before['upgrade']['configuration'])
        self.assertEqual(value['upgrade']['assistant']['artifacts']['ai'], before['upgrade']['assistant']['artifacts']['ai'])
        self.assertEqual(value['controllers']['lifecycle_adapter.py'], before['controllers']['lifecycle_adapter.py'])
        self.assertEqual(value['controllers']['core_release_guard.py'], 'f' * 64)

    def test_derives_a_second_reviewed_successor_from_the_active_published_core(self):
        installed = guard.render_assistant_rollout_successor_policy(self.old, self.plan)
        prior = deepcopy(installed)
        plan = deepcopy(self.plan)
        plan['current_release'] = {
            'commit_sha': self.candidate['commit_sha'],
            'artifact_sha256': self.candidate['artifact_sha256'],
            'accepted_record_sha256': '7' * 64,
        }
        proof = plan['successor']
        proof['ai_snapshot_core'] = deepcopy(self.plan['current_release'])
        proof['candidate'].update(commit_sha='6'*40, artifact_sha256='6'*64, payload_fingerprint='5'*64)
        proof['web']['commit_sha'] = '4'*40
        plan['operational']['policy']['before_sha256'] = '8' * 64

        value = guard.render_assistant_rollout_successor_policy(installed, plan)

        self.assertEqual(installed, prior)
        self.assertEqual(value['upgrade']['baseline_release'], plan['current_release'])
        self.assertEqual(value['upgrade']['candidate'], proof['candidate'])
        self.assertEqual(value['upgrade']['assistant']['compatible_recovery_jar_sha256'], self.candidate['artifact_sha256'])
        self.assertEqual(value['upgrade']['core_followup']['predecessor_policy_sha256'], '8'*64)
        self.assertEqual(value['upgrade']['assistant']['artifacts']['ai'], prior['upgrade']['assistant']['artifacts']['ai'])

    def test_catalog_admin_plan_binds_the_migration_suffix_without_replacing_the_prefix(self):
        from assistant_rollout_prepare import catalog_admin_migrations

        original = [{'version':name[:4], 'name':name, 'sha256':digest, 'path':'/retained/'+name}
                    for name,digest in [*ar.MIGRATION_SHA256.items(), ar.STUDIO_MIGRATION]]
        self.old['upgrade']['assistant']['migrations'] = deepcopy(original)
        self.old['runtime_modules']['assistant_release.py'] = '2'*64
        self.plan['schema'] = controller.SUCCESSOR
        self.plan['files']['assistant_release.py'] = {'after_sha256': '1'*64}
        bound = catalog_admin_migrations(original, ar)
        self.plan['successor']['migrations'] = bound

        value = guard.render_assistant_rollout_successor_policy(self.old, self.plan)

        self.assertEqual(value['upgrade']['assistant']['migrations'], bound)
        self.assertEqual(self.old['upgrade']['assistant']['migrations'], original)
        self.assertEqual(bound[:17], original)
        self.assertEqual([entry['version'] for entry in bound[-2:]], ['V018', 'V019'])
        self.assertIn('assistant_release.py', controller.files(self.plan))
        self.assertEqual(value['runtime_modules']['assistant_release.py'], '1'*64)
        with self.assertRaisesRegex(guard.Refused, 'catalog_admin_migration_prefix'):
            self.plan['successor']['migrations'][0]['path'] = '/rebound/V001__catalog_contract.sql'
            guard.render_assistant_rollout_successor_policy(self.old, self.plan)

    def test_tavily_binds_core_configuration_and_uses_it_as_next_rollback_baseline(self):
        from core_business import TAVILY_CONFIGURATION
        from assistant_rollout_prepare import catalog_admin_migrations

        upgrade = self.old['upgrade']
        original = [{'version': name[:4], 'name': name, 'sha256': digest, 'path': '/retained/' + name}
                    for name, digest in [*ar.MIGRATION_SHA256.items(), ar.STUDIO_MIGRATION]]
        upgrade['assistant'].update(mode='enabled', retrieval_profile='artwork-only-v1', migrations=original)
        upgrade['configuration']['assistant'] = {'enabled': True}
        self.old['runtime_modules'].update({'assistant_acceptance.py': '2'*64, 'assistant_release.py': '3'*64})
        self.plan['schema'] = controller.SUCCESSOR
        proof = self.plan['successor']
        proof['tavily'] = {'configuration': TAVILY_CONFIGURATION, 'after_sha256': '8'*64}
        proof['migrations'] = catalog_admin_migrations(original, ar)
        self.plan['files'].update({'assistant_acceptance.py': {'after_sha256': '9'*64},
                                   'assistant_release.py': {'after_sha256': '4'*64}})
        self.assertIn('assistant_acceptance.py', controller.files(self.plan))

        old = deepcopy(self.old)
        installed = guard.render_assistant_rollout_successor_policy(self.old, self.plan)
        self.assertEqual(self.old, old)
        bound = installed['upgrade']
        self.assertEqual(bound['assistant']['web_search_model_ids'], ['text', 'vision'])
        self.assertEqual(bound['assistant']['configuration_sha256'], '8'*64)
        self.assertEqual(bound['configuration'], {
            'before_sha256': 'c'*64, 'after_sha256': '8'*64,
            'assistant': {'enabled': True, **TAVILY_CONFIGURATION},
        })
        self.assertEqual(installed['runtime_modules']['assistant_acceptance.py'], '9'*64)

        next_plan = deepcopy(self.plan)
        next_plan['current_release'] = {**self.plan['current_release'], 'commit_sha': self.candidate['commit_sha'],
                                        'artifact_sha256': self.candidate['artifact_sha256']}
        next_proof = next_plan['successor']
        next_proof['candidate'].update(commit_sha='5'*40, artifact_sha256='5'*64, payload_fingerprint='5'*64)
        next_proof['ai_snapshot_core'] = self.plan['current_release']
        del next_proof['tavily'], next_proof['migrations']
        next_policy = guard.render_assistant_rollout_successor_policy(installed, next_plan)
        self.assertEqual(next_policy['upgrade']['configuration']['before_sha256'], '8'*64)
        self.assertEqual(next_policy['upgrade']['assistant']['retrieval_profile'], 'tavily-v1')

        del proof['migrations']
        with self.assertRaisesRegex(guard.Refused, 'illustration_tavily_predecessor'):
            guard.render_assistant_rollout_successor_policy(old, self.plan)

    def test_rejects_wrong_predecessor_or_repackaging(self):
        value = guard.render_assistant_rollout_successor_policy(self.old, self.plan)
        with self.assertRaisesRegex(guard.Refused, 'successor_predecessor'):
            guard.render_assistant_rollout_successor_policy(value, self.plan)
        self.candidate['payload_fingerprint'] = 'b' * 64
        with self.assertRaisesRegex(guard.Refused, 'successor_candidate'):
            guard.render_assistant_rollout_successor_policy(self.old, self.plan)


class SuccessorParentTests(unittest.TestCase):
    def setUp(self):
        self.original_core = {'commit_sha': '1'*40, 'artifact_sha256': '2'*64, 'accepted_record_sha256': '3'*64}
        self.ai = {'commit_sha': '4'*40, 'source_tree_sha256': '5'*64, 'record_sha256': '6'*64}
        self.prior_id = 'a'*64
        self.journal_id = 'b'*64
        self.original_id, self.original_receipt = '1'*64, '2'*64
        self.old_web = {'commit_sha': 'c'*40, 'selection_sha256': 'd'*64, 'reference_sha256': 'e'*64}
        self.rollout = {
            'ai_candidate': {'commit_sha': '4'*40},
            'ai_current_sha256': 'f'*64,
            'ai_active_sha256': '7'*64,
            'community': {'code_controller_sha256': '8'*64, 'code_plan_sha256': '9'*64},
        }
        self.parent = {
            'schema': guard.ASSISTANT_ILLUSTRATION_SUCCESSOR_APPROVAL,
            'current_release': self.original_core,
            'current_ai_release': self.ai,
            'operational': {'policy': {'before_sha256': '2'*64, 'after_sha256': '3'*64}},
            'installed_control': {'approval_sha256': self.original_id, 'journal_sha256': self.original_receipt},
            'successor': {'web': self.old_web, 'ai_journal_sha256': '4'*64, 'ai_snapshot_sha256': '5'*64},
            'assistant_rollout': {**self.rollout, 'web_commit': '6'*40},
        }
        self.plan = {
            'current_release': {'commit_sha': '9'*40, 'artifact_sha256': 'a'*64, 'accepted_record_sha256': 'b'*64},
            'installed_control': {'approval_sha256': self.prior_id, 'journal_sha256': self.journal_id},
            'operational': {'policy': {'before_sha256': '3'*64}},
            'current_ai_release': self.ai,
            'frontend': {key: self.old_web[key] for key in ('selection_sha256', 'reference_sha256')},
            'assistant_rollout': {**self.rollout, 'web_commit': self.old_web['commit_sha']},
            'successor': {'ai_snapshot_core': deepcopy(self.original_core),
                          'ai_journal_sha256': '4'*64, 'ai_snapshot_sha256': '5'*64},
        }
        self.receipt = {'schema': self.parent['schema'], 'approval_sha256': self.prior_id, 'phase': 'INSTALLED'}

    def read(self, file, expected):
        if expected == self.original_id:
            return {
                'schema': guard.ASSISTANT_ILLUSTRATION_APPROVAL_SCHEMA,
                'operational': {'policy': {'after_sha256': '2'*64}},
                'assistant_rollout': {**self.rollout, 'web_commit': self.parent['assistant_rollout']['web_commit']},
            }
        if expected == self.original_receipt:
            return {'schema': guard.ASSISTANT_ILLUSTRATION_APPROVAL_SCHEMA, 'phase': 'INSTALLED',
                    'approval_sha256': self.original_id}
        if file.name == 'approval.json':
            self.assertEqual(expected, self.prior_id)
            return self.parent
        self.assertEqual(expected, self.journal_id)
        self.assertEqual(file.name, 'journal.json')
        return self.receipt

    def test_second_successor_preserves_published_web_rollback_and_original_ai_binding(self):
        parent, folder = guard.load_assistant_rollout_successor_parent(self.plan, read=self.read)
        self.assertEqual(parent, self.parent)
        self.assertEqual(folder.name, self.prior_id)
        self.assertEqual(self.plan['successor']['ai_snapshot_core'], parent['current_release'])

    def test_next_core_accepts_only_the_reviewed_committed_critic_identity(self):
        self.parent['successor']['candidate'] = self.plan['current_release']
        new_ai = {'commit_sha': 'e'*40, 'source_tree_sha256': 'f'*64, 'record_sha256': 'a'*64}
        self.parent['successor']['critic_candidate'] = new_ai
        self.plan['current_ai_release'] = new_ai
        self.plan['successor']['ai_snapshot_core'] = self.plan['current_release']
        self.assertEqual(guard.load_assistant_rollout_successor_parent(self.plan, read=self.read)[0], self.parent)
        self.plan['current_ai_release'] = dict(new_ai, commit_sha='d'*40)
        with self.assertRaisesRegex(guard.Refused, 'illustration_successor_critic_parent'):
            guard.load_assistant_rollout_successor_parent(self.plan, read=self.read)

    def test_live_ai_verifier_keeps_the_snapshot_bound_to_the_original_core(self):
        tx = '1' * 32
        documents = {
            'CURRENT.json': {'schema': 'R25_AI_CURRENT_V1', 'release': self.ai},
            'ACTIVE.json': {'schema': 'R25_AI_ACTIVE_V1', 'transaction_id': tx},
            'journal.json': {'schema': 'R25_AI_TRANSACTION_V1', 'phase': 'COMMITTED',
                             'candidate': self.ai, 'transaction_id': tx, 'snapshot_sha256': '5'*64},
            'snapshot.json': {'schema': 'R25_AI_SNAPSHOT_V1', 'candidate': self.ai,
                              'transaction_id': tx, 'core': self.original_core},
            'POLICY.json': {'source_owner': [0, 0]},
            'record.json': {},
        }
        policy = {'upgrade': {'core_followup': {'ai_policy_sha256': 'a'*64, 'ai_configuration_sha256': 'b'*64}},
                  'installation': {'private_owner': [0, 0]}}
        parent_folder = guard.STORE/'controller-upgrades'/self.prior_id
        with patch.object(guard, 'private_record', side_effect=lambda path, expected: documents[path.name]), \
             patch.object(guard, 'load_assistant_rollout_successor_parent', return_value=(self.parent, parent_folder)), \
             patch.object(guard, 'handoff_values', return_value={'R25_AI_RELEASE_POLICY_SHA256': 'a'*64}), \
             patch.object(guard, 'read_file'), patch.object(guard, '_rollout_ai_inventory', return_value={}), \
             patch.object(guard, '_verify_rollout_live_ai'), \
             patch.object(guard, 'verify_assistant_rollout_core', return_value=self.plan['current_release']), \
             patch.object(guard, 'verify_assistant_rollout_successor_web') as web:
            self.assertEqual(guard.verify_assistant_rollout_successor_ai(policy, self.plan, parent_folder, for_start=True),
                             self.ai)
            web.assert_called_once_with(policy, self.plan, None)
            documents['snapshot.json']['core'] = self.plan['current_release']
            with self.assertRaisesRegex(guard.Refused, 'illustration_successor_ai_provenance'):
                guard.verify_assistant_rollout_successor_ai(policy, self.plan, parent_folder, for_start=True)

    def test_refuses_rebound_ai_snapshot_or_web_rollback(self):
        for field, bad in (
            ('ai_snapshot_core', {**self.original_core, 'commit_sha': '9'*40}),
            ('ai_snapshot_sha256', '9'*64),
        ):
            changed = deepcopy(self.plan)
            changed['successor'][field] = bad
            with self.assertRaisesRegex(guard.Refused, 'illustration_successor_ai_parent'):
                guard.load_assistant_rollout_successor_parent(changed, read=self.read)
        changed = deepcopy(self.plan)
        changed['assistant_rollout']['web_commit'] = self.parent['assistant_rollout']['web_commit']
        with self.assertRaisesRegex(guard.Refused, 'illustration_successor_web_parent'):
            guard.load_assistant_rollout_successor_parent(changed, read=self.read)

    def test_third_successor_keeps_the_original_ai_anchor_and_checks_historical_receipts(self):
        first, second, third = (deepcopy(item) for item in (self.parent, self.plan, self.plan))
        original_id, original_receipt = '1'*64, '2'*64
        second_id, second_receipt = '6'*64, '7'*64
        first['installed_control'] = {'approval_sha256': original_id, 'journal_sha256': original_receipt}
        first['operational']['policy']['before_sha256'] = '2'*64
        original = {
            'schema': guard.ASSISTANT_ILLUSTRATION_APPROVAL_SCHEMA,
            'operational': {'policy': {'after_sha256': '2'*64}},
            'assistant_rollout': {**self.rollout, 'web_commit': first['assistant_rollout']['web_commit']},
        }
        second['schema'] = first['schema']
        second['operational']['policy']['after_sha256'] = '8'*64
        web = {'commit_sha': '8'*40, 'selection_sha256': '7'*64, 'reference_sha256': '6'*64}
        second['successor']['web'] = web
        third['installed_control'] = {'approval_sha256': second_id, 'journal_sha256': second_receipt}
        third['operational']['policy']['before_sha256'] = '8'*64
        third['frontend'] = {key: web[key] for key in ('selection_sha256', 'reference_sha256')}
        third['assistant_rollout']['web_commit'] = web['commit_sha']
        records = {
            original_id: original,
            original_receipt: {'schema': original['schema'], 'phase': 'INSTALLED', 'approval_sha256': original_id},
            self.prior_id: first,
            self.journal_id: self.receipt,
            second_id: second,
            second_receipt: {'schema': second['schema'], 'phase': 'INSTALLED', 'approval_sha256': second_id},
        }

        def read(_path, expected):
            return records[expected]

        parent, folder = guard.load_assistant_rollout_successor_parent(third, read=read)
        self.assertEqual(parent, second)
        self.assertEqual(folder.name, second_id)
        self.assertEqual(
            [(doc, path.name) for doc, path in guard.load_assistant_rollout_ancestry(third, read=read)],
            [(second, second_id), (first, self.prior_id), (original, original_id)],
        )
        for record in (original_receipt, self.journal_id, second_receipt):
            with self.subTest(record=record):
                saved = records[record]
                records[record] = dict(saved, phase='RESTORED')
                try:
                    with self.assertRaisesRegex(guard.Refused, 'illustration_successor_controller_parent'):
                        guard.load_assistant_rollout_successor_parent(third, read=read)
                finally:
                    records[record] = saved
        second['successor']['ai_snapshot_core'] = second['current_release']
        third['successor']['ai_snapshot_core'] = second['current_release']
        with self.assertRaisesRegex(guard.Refused, 'illustration_successor_ai_parent'):
            guard.load_assistant_rollout_successor_parent(third, read=read)

    def test_refuses_missing_terminal_receipt_and_invalid_predecessor(self):
        self.receipt['phase'] = 'VERIFY_INTENT'
        with self.assertRaisesRegex(guard.Refused, 'illustration_successor_controller_parent'):
            guard.load_assistant_rollout_successor_parent(self.plan, read=self.read)
        self.receipt['phase'] = 'INSTALLED'
        self.parent['successor']['ai_snapshot_core'] = self.original_core
        with self.assertRaisesRegex(guard.Refused, 'illustration_successor_controller_parent'):
            guard.load_assistant_rollout_successor_parent(self.plan, read=self.read)


class CriticTransitionTests(unittest.TestCase):
    def setUp(self):
        self.old = dict(commit_sha='a'*40, source_tree_sha256='a'*64, record_sha256='b'*64)
        self.new = dict(commit_sha='b'*40, source_tree_sha256='b'*64, record_sha256='c'*64)
        old_core = dict(commit_sha='c'*40, artifact_sha256='c'*64, accepted_record_sha256='d'*64)
        self.core = dict(commit_sha='d'*40, artifact_sha256='d'*64, accepted_record_sha256='e'*64)
        self.before = dict(schema='R25_AI_CURRENT_V1', release=self.old, previous=None, transaction_id='1'*32)
        self.before_active = dict(schema='R25_AI_ACTIVE_V1', transaction_id='1'*32)
        self.name = 'critic-service/app/assistant/execution.py'
        self.old_files = {self.name: {'sha256': '1'*64, 'bytes': 64}}
        self.new_files = {self.name: {'sha256': '2'*64, 'bytes': 64}}
        self.value = {'upgrade': {'candidate': self.core, 'core_followup': {'ai_policy_sha256': 'f'*64}}}
        self.approval = {'current_release': old_core, 'frontend': {'before': True},
                         'successor': {'critic_candidate': self.new}}
        self.docs = {'CURRENT.json': self.before, 'ACTIVE.json': self.before_active}
        before_journal = dict(schema='R25_AI_TRANSACTION_V1', transaction_id='1'*32, phase='COMMITTED',
                              candidate=self.old)
        stack = ExitStack()
        self.addCleanup(stack.close)
        for name, result in {
            'successor_ai_baseline': (self.before, self.before_active, before_journal,
                                      {'source_owner': [1, 1]}, self.old_files),
            'assistant_rollout_binding_module': binding,
            '_rollout_ai_candidate': (self.new, self.new_files),
            'verify_assistant_rollout_core': self.core,
            '_successor_core_committed_at': 1,
            'verify_assistant_rollout_successor_web': True,
            'frontend_digests': {'after': True},
            '_verify_rollout_live_ai': None,
        }.items():
            setattr(self, name, stack.enter_context(patch.object(guard, name, return_value=result)))
        stack.enter_context(patch.object(guard, 'private_record', side_effect=lambda path, *args: self.docs[path.name]))

    def verify(self, *, candidate=None, for_start=True):
        return guard.verify_critic_successor(self.value, self.approval, Path('/test'), candidate=candidate,
                                             for_start=for_start)

    def test_candidate_requires_reviewed_identity_and_web_receipt(self):
        self.assertEqual(self.verify(candidate=self.new), self.old)
        with self.assertRaisesRegex(guard.Refused, 'illustration_critic_candidate_selection'):
            self.verify(candidate=dict(self.new, commit_sha='e'*40))
        self.frontend_digests.return_value = self.approval['frontend']
        with self.assertRaisesRegex(guard.Refused, 'illustration_critic_committed_core_and_web_required'):
            self.verify(candidate=self.new)

    def test_selects_candidate_after_install_and_previous_version_for_recovery(self):
        tx = '2'*32
        self.docs['ACTIVE.json'] = dict(schema='R25_AI_ACTIVE_V1', transaction_id=tx)
        self.docs['journal.json'] = dict(schema='R25_AI_TRANSACTION_V1', transaction_id=tx, phase='START_INTENT',
                                         current=self.old, candidate=self.new, snapshot_sha256='a'*64)
        self.docs['snapshot.json'] = dict(schema='R25_AI_SNAPSHOT_V1', transaction_id=tx, current=self.old,
                                          candidate=self.new, before_current=self.before, core=self.core,
                                          changed_roles=['critic'], created_directories=[], source_owner=[1, 1],
                                          files={self.name: {'before': self.old_files[self.name],
                                                             'after': self.new_files[self.name]}})
        self.assertEqual(self.verify(), self.new)
        self.docs['journal.json']['phase'] = 'RECOVERY_REQUIRED'
        self.assertIsNone(self.verify(for_start=False))
        with self.assertRaisesRegex(guard.Refused, 'rollout_ai_recovery_required'):
            self.verify()
        self.docs['journal.json']['phase'] = 'RESTORE_START_INTENT'
        self.assertEqual(self.verify(), self.old)
        self.docs['journal.json']['phase'] = 'RESTORED'
        self.assertEqual(self.verify(for_start=False), self.old)
        self.docs['snapshot.json']['changed_roles'] = ['critic', 'guide']
        with self.assertRaisesRegex(guard.Refused, 'rollout_ai_snapshot_identity'):
            self.verify(for_start=False)

    def test_core_rollback_refuses_a_critic_that_has_not_been_restored(self):
        value = {'upgrade': {'core_followup': {'schema': guard.ASSISTANT_ILLUSTRATION_SUCCESSOR_SCHEMA}}}
        approval = dict(self.approval, assistant_rollout={'ai_active_sha256': 'e'*64})
        self.docs['ILLUSTRATION_AI_ACTIVE.json'] = self.before_active
        self.docs['ACTIVE.json'] = dict(schema='R25_AI_ACTIVE_V1', transaction_id='2'*32)
        self.docs['journal.json'] = {'phase': 'COMMITTED'}
        with patch.object(guard, 'load_assistant_rollout_approval',
                          return_value=(approval, Path('/test'), 'INSTALLED')), \
                patch.object(guard, 'verify_critic_successor') as verify:
            with self.assertRaisesRegex(guard.Refused, 'illustration_restore_critic_before_core_rollback'):
                guard.require_critic_restored_before_core_rollback(value)
            verify.assert_not_called()
            self.docs['journal.json']['phase'] = 'RESTORED'
            guard.require_critic_restored_before_core_rollback(value)
            verify.assert_called_once_with(value, approval, Path('/test'), candidate=None, for_start=False)


class RolloutControllerRefreshTests(unittest.TestCase):
    def setUp(self):
        self.original = {'schema': guard.ASSISTANT_ILLUSTRATION_SUCCESSOR_APPROVAL, 'successor': {'candidate': 'bound'},
                         'files': {'core_release_guard.py': {'before_sha256': '1'*64, 'after_sha256': '2'*64},
                                   'vmm_controller.py': {'before_sha256': '3'*64, 'after_sha256': '4'*64}},
                         'operational': {'guard': {'before_sha256': '1'*64, 'after_sha256': '2'*64},
                                         'handoff': {'before_sha256': '5'*64, 'after_sha256': '6'*64},
                                         'policy': {'before_sha256': '7'*64, 'after_sha256': '8'*64}}}
        self.revision = {'schema': 'R25_ILLUSTRATION_CONTROLLER_REFRESH_V1', 'approval_sha256': '9'*64,
                         'journal_sha256': 'a'*64, 'review_sha256': 'b'*64, 'context_sha256': 'c'*64}
        self.after = {'guard': 'f'*64, 'vmm_controller.py': 'e'*64, 'handoff': 'd'*64}

    def test_control_refresh_keeps_the_existing_application_binding(self):
        refreshed = guard.render_rollout_controller_refresh(self.original, self.revision, self.after)
        self.assertEqual(refreshed['successor'], self.original['successor'])
        self.assertEqual(refreshed['operational']['policy'], self.original['operational']['policy'])
        self.assertEqual(refreshed['operational']['guard']['after_sha256'], self.after['guard'])
        self.assertEqual(refreshed['files']['core_release_guard.py']['after_sha256'], self.after['guard'])
        self.assertEqual(self.original['operational']['guard']['after_sha256'], '2'*64)

    def test_revision_cannot_rewrite_the_application_policy_or_reuse_a_refresh(self):
        refreshed = guard.render_rollout_controller_refresh(self.original, self.revision, self.after)
        with self.assertRaises(guard.Refused):
            guard.render_rollout_controller_refresh(self.original, self.revision, self.after | {'policy': '0'*64})
        with self.assertRaises(guard.Refused):
            guard.render_rollout_controller_refresh(refreshed, self.revision, self.after)


class SuccessorWebTests(unittest.TestCase):
    def test_old_web_remains_startable_with_either_core(self):
        before = {'selection_sha256': 'a' * 64, 'reference_sha256': 'b' * 64}
        after = {'selection_sha256': 'c' * 64, 'reference_sha256': 'd' * 64, 'commit_sha': 'e' * 40}
        approval = {'frontend': before, 'assistant_rollout': {'web_commit': 'f' * 40},
                    'successor': {'web': after}}
        for core_at in (None, 100):
            with self.subTest(core_at=core_at), patch.object(guard, 'frontend_digests', return_value=before), \
                 patch.object(guard, '_verify_independent_web_history') as receipts, \
                 patch.object(guard, '_verify_rollout_live_web', return_value=True) as live:
                self.assertTrue(guard.verify_assistant_rollout_successor_web({}, approval, core_at))
                receipts.assert_not_called()
                live.assert_called_once_with({}, 'f' * 40, before['selection_sha256'])


class IndependentWebReceiptTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.runtime = Path(temp.name)
        self.paths = self.runtime / 'selection.json', self.runtime / 'selection.reference'
        self.before = self.pair('a')
        self.anchor = self.pair('b')
        self.intermediate = self.pair('c')
        self.current = self.pair('d')
        self.core_at = 1790000000
        self.archive = 'f' * 64
        self.approval = {'frontend': self.hashes(self.before), 'assistant_rollout': {'web_commit': 'a' * 40},
                         'successor': {'web': self.hashes(self.anchor) | {
                             'commit_sha': 'b' * 40, 'github_run_id': '1', 'github_run_attempt': '1',
                             'archive_sha256': self.archive, 'build_id': 'build-b'}}}
        for name, value in [('LOCK', self.runtime / 'lock'), ('frontend_paths', lambda: self.paths),
                            ('read_file', self.read)]:
            mocked = patch.object(guard, name, value)
            mocked.start()
            self.addCleanup(mocked.stop)
        live = patch.object(guard, '_verify_rollout_live_web', return_value=True)
        self.verify_live = live.start()
        self.addCleanup(live.stop)
        self.receipt(1, self.before, self.anchor, 'b')
        self.receipt(2, self.anchor, self.intermediate, 'c')
        self.receipt(3, self.intermediate, self.current, 'd')
        self.select(self.current)

    def select(self, pair):
        for path, data in zip(self.paths, pair, strict=True):
            path.write_bytes(data)

    @staticmethod
    def hashes(pair):
        return dict(zip(('selection_sha256', 'reference_sha256'),
                        (sha256(item).hexdigest() for item in pair), strict=True))

    @staticmethod
    def pair(identity):
        commit, build = identity * 40, 'build-' + identity
        selection = guard.encoded({'commit_sha': commit, 'build_id': build, 'provenance': {'kind': 'git_commit'}})
        reference = (f'schema=ARTLIVE_FRONTEND_SELECTION_REFERENCE_V1\nselection_sha256={sha256(selection).hexdigest()}'
                     f'\ncommit_sha={commit}\nbuild_id={build}\n').encode()
        return selection, reference

    @staticmethod
    def read(path, *, expected=None, **kwargs):
        raw = path.read_bytes()
        guard.must(expected in (None, sha256(raw).hexdigest()), 'fixture_file_digest')
        return raw

    def receipt(self, index, before, after, commit, **overrides):
        stage = self.runtime / f'frontend-selection-transition-{(self.core_at + index) * 10**9}'
        stage.mkdir(exist_ok=True)
        state = {'state': 'COMMITTED', 'stage': str(stage), 'selection': str(self.paths[0]),
                 'reference': str(self.paths[1]), 'expected_commit': commit * 40,
                 'requested_ref': f'{commit * 40}-{index}-1', 'artifact_sha256': self.archive,
                 'expected_build_id': 'build-' + commit}
        for side, pair in (('old', before), ('new', after)):
            for name, data in zip(('selection', 'reference'), pair, strict=True):
                (stage / f'{side}.{name}').write_bytes(data)
                state[f'{side}_{name}_sha'] = sha256(data).hexdigest()
        (stage / 'state.json').write_bytes(guard.encoded(state | overrides))
        return stage

    def check_live(self, core_at):
        return guard.verify_assistant_rollout_successor_web({}, self.approval, core_at)

    def test_later_artifacts_are_allowed_after_the_reviewed_web_commit(self):
        self.assertTrue(self.check_live(self.core_at))
        self.verify_live.assert_called_once_with({}, 'd' * 40, self.hashes(self.current)['selection_sha256'])

    def test_later_web_release_cannot_run_before_the_core_commit(self):
        with self.assertRaises(guard.Refused):
            self.check_live(None)

    def test_receipts_cannot_skip_the_reviewed_anchor_or_intermediate_commit(self):
        self.receipt(2, self.before, self.intermediate, 'c')
        with self.assertRaises(guard.Refused):
            self.check_live(self.core_at)

    def test_newest_uncommitted_receipt_is_refused(self):
        self.receipt(3, self.intermediate, self.current, 'd', state='CONFIG_INSTALLED')
        with self.assertRaises(guard.Refused):
            self.check_live(self.core_at)

    def test_foreign_artifact_identity_or_tampered_snapshot_is_refused(self):
        self.receipt(2, self.anchor, self.intermediate, 'c', expected_build_id='other')
        with self.assertRaises(guard.Refused):
            self.check_live(self.core_at)
        stage = self.receipt(2, self.anchor, self.intermediate, 'c')
        (stage / 'new.reference').write_bytes(b'tampered')
        with self.assertRaises(guard.Refused):
            self.check_live(self.core_at)

    def test_reviewed_anchor_still_requires_the_exact_approved_artifact(self):
        self.receipt(1, self.before, self.anchor, 'b', artifact_sha256='e' * 64)
        with self.assertRaises(guard.Refused):
            self.check_live(self.core_at)

    def test_reviewed_anchor_without_later_releases_is_startable(self):
        stages = sorted(self.runtime.glob('frontend-selection-transition-*'))
        for stage in stages[1:]:
            for file in stage.iterdir():
                file.unlink()
            stage.rmdir()
        self.select(self.anchor)
        self.assertTrue(self.check_live(self.core_at))

    def test_baseline_retained_receipt_keeps_the_last_committed_release(self):
        self.receipt(4, self.current, self.pair('e'), 'e', state='BASELINE_RETAINED')
        self.assertTrue(self.check_live(self.core_at))

    def test_managed_rollback_to_reviewed_anchor_reuses_the_exact_chain(self):
        self.receipt(4, self.current, self.anchor, 'b')
        self.select(self.anchor)
        self.assertTrue(self.check_live(self.core_at))

    def test_mixed_selection_and_reference_are_refused(self):
        self.select((self.current[0], self.anchor[1]))
        with self.assertRaisesRegex(guard.Refused, 'successor_web_pair'):
            self.check_live(self.core_at)

    def web_identity(self, step, pair, identity, stage=None):
        if stage is None:
            stage = self.runtime / f'frontend-selection-transition-{(self.core_at + step) * 10**9}'
        return self.hashes(pair) | {
            'commit_sha': identity * 40, 'build_id': 'build-' + identity,
            'github_run_id': str(step), 'github_run_attempt': '1', 'archive_sha256': self.archive,
            'receipt_stamp': stage.name.rsplit('-', 1)[-1],
            'receipt_sha256': sha256((stage / 'state.json').read_bytes()).hexdigest(),
        }

    def retained_ancestry(self):
        fixture = SuccessorParentTests()
        fixture.setUp()
        fixture.parent['successor'].update(self.approval['successor'], candidate=fixture.plan['current_release'])
        fixture.parent['frontend'] = self.approval['frontend']
        fixture.plan['frontend'] = self.hashes(self.intermediate)
        fixture.plan['assistant_rollout']['web_commit'] = self.approval['successor']['web']['commit_sha']
        transaction_id, core_journal_sha = '1' * 32, '7' * 64
        fixture.plan['successor'].update(
            web=self.web_identity(2, self.intermediate, 'c'), core_journal_sha256=core_journal_sha,
            retained_web={'core_transaction_id': transaction_id},
        )
        journal_path = guard.STORE / 'transactions' / transaction_id / 'journal.json'
        journal = {
            'schema': 'R25_CORE_TRANSACTION_V1', 'transaction_id': transaction_id,
            'snapshot_id': transaction_id,
            'candidate': fixture.plan['current_release'], 'phase': 'COMMITTED',
            'history': [{'phase': 'COMMITTED', 'at_unix': self.core_at}],
        }

        def read(path, expected):
            if path == journal_path:
                self.assertEqual(expected, core_journal_sha)
                return journal
            return fixture.read(path, expected)

        return fixture, read, journal

    def test_retained_receipt_verifies_the_exact_archived_artifact_and_pair(self):
        web = self.web_identity(2, self.intermediate, 'c')
        guard.verify_retained_web_receipt(self.hashes(self.intermediate), web)
        with self.assertRaises(guard.Refused):
            guard.verify_retained_web_receipt(self.hashes(self.current), web)
        with self.assertRaises(guard.Refused):
            guard.verify_retained_web_receipt(self.hashes(self.intermediate), web | {'build_id': 'unknown'})
        stage = self.runtime / ('frontend-selection-transition-' + web['receipt_stamp'])
        (stage / 'new.reference').write_bytes(b'changed')
        with self.assertRaises(guard.Refused):
            guard.verify_retained_web_receipt(self.hashes(self.intermediate), web)

    def test_retained_ancestry_checks_archived_pair_at_approval_cutoff(self):
        fixture, read, _ = self.retained_ancestry()
        # Step 3 is already live. The reviewed predecessor is still step 2.
        parent, _ = guard.load_assistant_rollout_successor_parent(fixture.plan, read=read)
        self.assertEqual(parent, fixture.parent)

    def test_retained_ancestry_rejects_an_uncommitted_or_foreign_core_base(self):
        fixture, read, journal = self.retained_ancestry()
        journal['phase'] = 'ACCEPTED'
        with self.assertRaises(guard.Refused):
            guard.load_assistant_rollout_successor_parent(fixture.plan, read=read)
        journal['phase'] = 'COMMITTED'
        journal['candidate'] = fixture.original_core
        with self.assertRaises(guard.Refused):
            guard.load_assistant_rollout_successor_parent(fixture.plan, read=read)

    def test_retained_ancestry_rejects_a_disjoint_web_fork(self):
        fixture, read, _ = self.retained_ancestry()
        stage = self.receipt(2, self.pair('e'), self.intermediate, 'c')
        fixture.plan['successor']['web'] = self.web_identity(2, self.intermediate, 'c', stage)
        with self.assertRaises(guard.Refused):
            guard.load_assistant_rollout_successor_parent(fixture.plan, read=read)

    def test_a_later_core_can_retain_the_same_already_reviewed_web_artifact(self):
        fixture, read, journal = self.retained_ancestry()
        prior = fixture.parent['successor']
        prior['retained_web'] = {'core_transaction_id': '9' * 32}
        prior['web'] = fixture.plan['successor']['web']
        fixture.parent['frontend'] = fixture.plan['frontend']
        journal['history'][-1]['at_unix'] = self.core_at + 10
        # The matching Web receipt may precede the current Core. The complete
        # ancestry loader independently validates that already-retained parent.
        guard._verify_retained_web_parent(fixture.plan, fixture.parent, read)
        fixture.plan['successor']['web'] = prior['web'] | {'archive_sha256': '6' * 64}
        with self.assertRaises(guard.Refused):
            guard._verify_retained_web_parent(fixture.plan, fixture.parent, read)

    def test_retained_pair_is_startable_with_old_or_new_core_without_web_switch(self):
        fixture, _, _ = self.retained_ancestry()
        self.select(self.intermediate)
        for core_at in (None, self.core_at + 2):
            with self.subTest(core_at=core_at):
                self.assertTrue(guard.verify_assistant_rollout_successor_web({}, fixture.plan, core_at))
        self.verify_live.assert_called_with({}, 'c' * 40, self.hashes(self.intermediate)['selection_sha256'])

    def test_after_retained_core_commit_a_new_web_must_descend_from_retained_pair(self):
        fixture, _, _ = self.retained_ancestry()
        with self.assertRaises(guard.Refused):
            guard.verify_assistant_rollout_successor_web({}, fixture.plan, None)
        self.assertTrue(guard.verify_assistant_rollout_successor_web({}, fixture.plan, self.core_at + 2))
        self.verify_live.assert_called_once_with({}, 'd' * 40, self.hashes(self.current)['selection_sha256'])
        self.receipt(3, self.anchor, self.current, 'd')
        with self.assertRaises(guard.Refused):
            guard.verify_assistant_rollout_successor_web({}, fixture.plan, self.core_at + 2)

    def test_independent_web_may_advance_a_retained_anchor_only_after_core_commit(self):
        fixture, _, _ = self.retained_ancestry()
        self.select(self.intermediate)
        value = {'upgrade': {'core_followup': {'schema': guard.ASSISTANT_ILLUSTRATION_SUCCESSOR_SCHEMA}}}
        with patch.object(guard.BusinessGuard, 'verify_lease'), \
             patch.object(guard, 'handoff_values'), \
             patch.object(guard, 'assistant_rollout_policy', return_value=value), \
             patch.object(guard, 'load_assistant_rollout_approval', return_value=(fixture.plan, None, 'INSTALLED')), \
             patch.object(guard, 'verify_assistant_rollout_core'), \
             patch.object(guard, '_successor_core_committed_at', side_effect=[self.core_at + 2, None]):
            guard.require_independent_web_publication(101)
            with self.assertRaises(guard.Refused):
                guard.require_independent_web_publication(101)


if __name__ == '__main__':
    unittest.main()
