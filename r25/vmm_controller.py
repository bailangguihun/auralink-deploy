"""Bound optional VMM controller extension; never an application publication.

Production CLI uses fixed roots. Fixture Runtime is Python-only and cannot be
selected by environment/CLI. Original overlay approvals and accepted records remain immutable. The base
overlay changes only effective control hashes. A separate finite successor
binding may replace the Core policy under its own exact approval and journal,
while preserving this overlay, disabled role, token and historical records.
"""
from __future__ import annotations
import argparse
import ast
import contextlib
import copy
import fcntl
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import zipfile

ROOT = Path('/root/autodl-tmp/artlive-r25-native-pg16/handoff-production-20260923T062101Z')
LOCK = Path('/root/autodl-tmp/auralink-web-deploy/runtime/frontend-deployment.lock')
SCHEMA = 'R25_VMM_CONTROLLER_PLAN_V1'
MANIFEST_SCHEMA = 'R25_VMM_CONTROLLER_BUNDLE_V1'
MODULES = ('core_release_guard.py', 'vmm_controller.py', 'vmm_lifecycle.py', 'vmm_service.py')
PHASES = {'PREPARED', 'INSTALL_INTENT', 'INSTALLED', 'RESTORE_INTENT', 'RESTORED', 'RECOVERY_REQUIRED'}
BASE_LIFECYCLE = '783c10bca59e8723c2a208970efd566890776aff8813a536bbc4c8e069d1fda3'
BASE_GUARD = '8ae03f1879077d526bef83f601df4b59195c139cf654964229d11b8012f69dd1'
MAX_FILE = 4 * 1024 * 1024
SUPERVISOR_SHA = 'fc52bce2b67f84232147d9b8d52da1dac60e9816bf051b11b1132f888749b54e'
APP_CONTROL_SHA = '3916a817cb5a9094de61a14e6d05b9706a6a0711a30b15ebcb9a6c55a88ecac7'


class Refused(RuntimeError): pass

def must(condition, why):
    if not condition: raise Refused(why)

def sha(raw): return hashlib.sha256(raw).hexdigest()

def encoded(value): return json.dumps(value, sort_keys=True, separators=(',', ':')).encode() + b'\n'

def digest(value, length=64):
    must(type(value) is str and re.fullmatch('[0-9a-f]{'+str(length)+'}', value) is not None, 'digest_format')
    return value

def env_values(raw):
    values = {}
    for line in raw.decode().splitlines():
        if not line or line.startswith('#'): continue
        must('=' in line, 'handoff_syntax')
        key, value = line.split('=', 1)
        must(key not in values, 'handoff_duplicate')
        values[key] = value
    return values


def read(path, owner=(0, 0), mode=0o600, expected=None):
    path = Path(path)
    for p in (path, *path.parents): must(not p.is_symlink(), 'symlink_path')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        a = os.fstat(fd)
        must(stat.S_ISREG(a.st_mode) and a.st_nlink == 1 and (a.st_uid, a.st_gid) == tuple(owner)
             and stat.S_IMODE(a.st_mode) == mode and a.st_size <= MAX_FILE, 'file_identity')
        with os.fdopen(os.dup(fd), 'rb') as stream: raw = stream.read(MAX_FILE + 1)
        b = os.fstat(fd)
        must((a.st_ino,a.st_size,a.st_mtime_ns,a.st_ctime_ns) == (b.st_ino,b.st_size,b.st_mtime_ns,b.st_ctime_ns)
             and len(raw) == a.st_size, 'file_changed')
        must(expected is None or sha(raw) == digest(expected), 'file_digest')
        return raw
    finally: os.close(fd)


def json_bytes(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            must(key not in result, 'json_duplicate_key'); result[key] = value
        return result
    return json.loads(raw, object_pairs_hook=pairs)


def json_read(path, owner=(0,0), expected=None):
    return json_bytes(read(path, owner, expected=expected))


class Runtime:
    """Actual file/CAS/flock adapter; non-production paths only via Python tests."""
    def __init__(self, root=ROOT, lock=LOCK, *, private=(0,0), scripts=(1000,1000), supervise=None):
        self.root, self.lock = Path(root), Path(lock)
        self.private, self.scripts = tuple(private), tuple(scripts)
        self.store = self.root/'runtime/vmm-controller'
        self.supervise = supervise or self._supervise
        self.fd = None

    def _supervise(self, mode):
        must(self.root == ROOT and self.lock == LOCK and os.geteuid() == 0, 'production_only')
        read(ROOT/'operations/r25-production-app-supervisor.sh',self.scripts,0o700,SUPERVISOR_SHA)
        read(ROOT/'operations/r25-production-app-control.sh',self.scripts,0o700,APP_CONTROL_SHA)
        env = {'PATH':'/usr/bin:/bin', 'LANG':'C.UTF-8', 'R25_ROOT':str(ROOT),
               'ARTLIVE_R25_HANDOFF_CONFIG':str(ROOT/'runtime/handoff-control.env')}
        result = subprocess.run([str(ROOT/'operations/r25-production-app-supervisor.sh'), mode],
            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=35)
        must(result.returncode == 0, 'watchdog_'+mode+'_failed')

    def mkdir(self, path):
        path = Path(path)
        must(path == self.store or self.store in path.parents, 'state_path')
        for p in reversed([path,*path.parents]):
            if p == self.store or self.store in p.parents:
                if not p.exists(): p.mkdir(mode=0o700); os.chown(p,*self.private)
                st = p.lstat(); must(stat.S_ISDIR(st.st_mode) and not p.is_symlink() and
                    (st.st_uid,st.st_gid,stat.S_IMODE(st.st_mode)) == (*self.private,0o700), 'state_directory')

    @contextlib.contextmanager
    def lease(self):
        read(self.lock, self.private)
        fd = os.open(self.lock, os.O_RDWR | os.O_NOFOLLOW)
        try:
            a,b = os.fstat(fd),self.lock.stat()
            must((a.st_dev,a.st_ino)==(b.st_dev,b.st_ino), 'lease_inode')
            try: fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError: raise Refused('shared_publication_busy') from None
            self.fd=fd; yield
        finally: self.fd=None; os.close(fd)

    def atomic(self, path, raw, *, before=None, owner=None, mode=0o600):
        must(self.fd is not None, 'lease_required')
        path=Path(path); owner=tuple(owner or self.private)
        if path.exists() or path.is_symlink():
            must(before is not None,'target_already_exists');read(path,owner,mode,before)
        else: must(before is None,'target_missing')
        for p in (path.parent,*path.parent.parents): must(not p.is_symlink(),'symlink_path')
        tmp=path.with_name(path.name+'.vmm-new-'+os.urandom(8).hex())
        fd=os.open(tmp,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,mode)
        try:
            with os.fdopen(fd,'wb') as out:
                out.write(raw);out.flush();os.fchown(out.fileno(),*owner);os.fchmod(out.fileno(),mode);os.fsync(out.fileno())
            if before is None: must(not path.exists() and not path.is_symlink(),'target_appeared')
            else: read(path,owner,mode,before)
            os.replace(tmp,path)
            d=os.open(path.parent,os.O_DIRECTORY|os.O_NOFOLLOW)
            try: os.fsync(d)
            finally: os.close(d)
        finally:
            if tmp.exists(): tmp.unlink()

    def write_state(self,path,value):
        old=sha(read(path,self.private)) if path.exists() else None
        self.atomic(path,encoded(value),before=old)

    def targets(self):
        p=self.root/'operations/r25-publisher'
        return {'vmm_controller.py':(p/'vmm_controller.py',self.private,0o600),
            'vmm_lifecycle.py':(p/'vmm_lifecycle.py',self.private,0o600),
            'vmm_service.py':(p/'vmm_service.py',self.private,0o600),
            'publisher-guard':(p/'core_release_guard.py',self.private,0o600),
            'operation-guard':(self.root/'operations/core_release_guard.py',self.scripts,0o700),
            'lifecycle':(self.root/'operations/lifecycle_adapter.py',self.scripts,0o700),
            'role':(self.root/'runtime/config/vmm-role.json',self.private,0o600),
            'handoff':(self.root/'runtime/handoff-control.env',self.private,0o600)}

    def preserved(self):
        return {name:self.root/rel for name,rel in {
            'policy':'runtime/core-publications/POLICY.json',
            'core-current':'runtime/core-publications/CURRENT.json',
            'ai-current':'runtime/ai-publications/CURRENT.json',
            'ai-policy':'runtime/ai-publications/POLICY.json',
            'application':'runtime/config/application.yml',
            'ai-configuration':'runtime/config/assistant-private/assistant-runtime.json',
            'frontend':'runtime/config/frontend-selection.json',
            'frontend-reference':'runtime/config/frontend-selection.reference',
            'original-controller-active':'runtime/core-publications/CONTROL_UPGRADE_ACTIVE.json',
            'java-proof':'runtime/app-pids/java.pid', 'guide-proof':'runtime/app-pids/guide.pid',
            'critic-proof':'runtime/app-pids/critic.pid'}.items()}

    def require_watchdog_stopped(self):
        proof=self.root/'runtime/app-supervisor.pid'
        if not proof.exists():return
        values=env_values(read(proof,self.private));pid=values.get('pid','')
        must(pid.isdigit() and values.get('start_ticks','').isdigit(),'watchdog_proof_invalid')
        try:
            raw=(Path('/proc')/pid/'stat').read_text();tail=raw[raw.rfind(')')+2:].split()
        except FileNotFoundError:return
        must(tail[0]=='Z','watchdog_must_be_stopped_before_mixed_recovery')

    def require_context(self, expected=None, *, runtime=False):
        # A legitimate stop/restart may temporarily remove PID proofs. Runtime
        # policy reads validate only this extension's immutable approval base;
        # the original guard owns live application/backup transaction checks.
        observed={name:sha(read(path,self.private)) for name,path in self.preserved().items()
                  if not runtime or name in {'policy','original-controller-active'}}
        if expected is not None:
            keys={'policy','original-controller-active'} if runtime else set(observed)
            must(all(observed[k]==expected[k] for k in keys),'preserved_context_drift')
        policy=json_read(self.preserved()['policy'],self.private)
        must(policy.get('schema')=='R25_CORE_BUSINESS_POLICY_V2' and
             policy.get('upgrade',{}).get('capability')=='assistant-v1' and
             'core_followup' in policy.get('upgrade',{}),'installed_assistant_followup_required')
        active=json_read(self.preserved()['original-controller-active'],self.private)
        ident=digest(active.get('approval_sha256'))
        journal=json_read(self.root/'runtime/core-publications/controller-upgrades'/ident/'journal.json',self.private)
        prior=json_read(self.root/'runtime/core-publications/controller-upgrades'/ident/'approval.json',self.private,ident)
        must(journal.get('phase')=='INSTALLED' and journal.get('approval_sha256')==ident and
             prior.get('schema') in {'R25_ASSISTANT_CORE_FOLLOWUP_BINDING_V1','R25_MANAGED_VMM_CORE_FOLLOWUP_BINDING_V1'} and
             prior.get('operational',{}).get('policy',{}).get('after_sha256')==observed['policy'],
             'prior_controller_incomplete_or_mismatched')
        if prior['schema']=='R25_MANAGED_VMM_CORE_FOLLOWUP_BINDING_V1':
            must(policy['upgrade']['core_followup'].get('schema')=='R25_MANAGED_VMM_CORE_FOLLOWUP_V1' and
                 prior.get('files',{}).get('core_release_guard.py',{}).get('after_sha256')==policy.get('controllers',{}).get('core_release_guard.py'),
                 'managed_core_controller_binding')
        if runtime:return observed
        for kind in ('core','ai'):
            store=self.root/f'runtime/{kind}-publications'
            current=json_read(store/'CURRENT.json',self.private); tx=current.get('transaction_id')
            must(type(tx)is str and re.fullmatch('[0-9a-f]{32}',tx),'transaction_identity')
            j=json_read(store/'transactions'/tx/'journal.json',self.private)
            must(j.get('phase')=='COMMITTED','application_not_committed')
            if (store/'ACTIVE.json').exists():
                marker=json_read(store/'ACTIVE.json',self.private); active_tx=marker.get('transaction_id')
                must(type(active_tx)is str and re.fullmatch('[0-9a-f]{32}',active_tx),'transaction_identity')
                must(json_read(store/'transactions'/active_tx/'journal.json',self.private).get('phase') in {'COMMITTED','RESTORED'},'active_application_transaction')
        backup=self.root/'runtime/assistant-backups/assistant-daily-v1/ACTIVE.json'
        if backup.exists():
            day=json_read(backup,self.private).get('day');must(type(day)is str and re.fullmatch('20[0-9]{2}-[0-9]{2}-[0-9]{2}',day),'backup_identity')
            must(json_read(backup.parent/'runs'/(day+'.json'),self.private).get('phase') in
                 {'COMMITTED','FAILED_RESUMED','RECOVERED_WITHOUT_REPLAY','PURGED'},'active_backup')
        return observed


def verify_bundle(rt, deploy):
    must(type(deploy)is dict and set(deploy)=={'repository','ref','commit','run_id','run_attempt','archive_sha256','manifest_sha256','tool_sha256'},'deploy_fields')
    must(deploy['repository']=='bailangguihun/auralink-deploy' and deploy['ref']=='refs/heads/release','formal_repository')
    digest(deploy['commit'],40)
    for key in ('run_id','run_attempt'): must(type(deploy[key])is str and re.fullmatch('[1-9][0-9]{0,19}',deploy[key]),'formal_run')
    folder=rt.root/'operations/r25-vmm-candidates'/deploy['commit']
    archive=read(folder/'vmm-extension.zip',rt.private,expected=deploy['archive_sha256'])
    manifest=json_read(folder/'manifest.json',rt.private,deploy['manifest_sha256'])
    must(set(manifest)=={'schema','repository','ref','commit','run_id','run_attempt','archive_sha256','files'} and
         manifest['schema']==MANIFEST_SCHEMA and all(manifest[k]==deploy[k] for k in ('repository','ref','commit','run_id','run_attempt','archive_sha256')),'manifest_provenance')
    records=manifest['files'];must(type(records)is list and [x.get('path') for x in records]==list(MODULES),'exact_extension_inventory')
    result={}
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        must(z.namelist()==list(MODULES) and len(z.infolist())==len(MODULES),'archive_inventory')
        for item in records:
            must(set(item)=={'path','bytes','sha256'} and type(item['bytes'])is int and 0<item['bytes']<=MAX_FILE,'manifest_file')
            inf=z.getinfo(item['path']);must(not stat.S_ISLNK(inf.external_attr>>16),'archive_symlink')
            raw=z.read(item['path']);must(len(raw)==item['bytes'] and sha(raw)==digest(item['sha256']),'archive_file_digest')
            must(read(folder/item['path'],rt.private,expected=item['sha256'])==raw,'delivered_source_mismatch')
            ast.parse(raw.decode()); result[item['path']]=raw
    must(sha(result['vmm_controller.py'])==deploy['tool_sha256'],'controller_tool_identity')
    must(not (folder/'__pycache__').exists() and not any(folder.glob('*.py[co]')),'bundle_bytecode')
    return folder,result


def renderer(folder, sources, before):
    # Only verified source bytes; no candidate-chosen script and no bytecode.
    name='_r25_verified_vmm_lifecycle_render';spec=importlib.util.spec_from_file_location(name,folder/'vmm_lifecycle.py')
    module=importlib.util.module_from_spec(spec)
    exec(compile(sources['vmm_lifecycle.py'],str(folder/'vmm_lifecycle.py'),'exec',dont_inherit=True),module.__dict__)
    return module.extend_lifecycle(before)


def render_handoff(before,rt,after):
    old=env_values(before)
    updates={'R25_LIFECYCLE_ADAPTER_SHA256':sha(after['lifecycle']),
             'R25_CORE_RELEASE_GUARD_SHA256':sha(after['operation-guard'])}
    additions={'R25_VMM_CONTROLLER':str(rt.targets()['vmm_controller.py'][0]),'R25_VMM_CONTROLLER_SHA256':sha(after['vmm_controller.py']),
               'R25_VMM_LIFECYCLE':str(rt.targets()['vmm_lifecycle.py'][0]),'R25_VMM_LIFECYCLE_SHA256':sha(after['vmm_lifecycle.py']),
               'R25_VMM_ROLE':str(rt.targets()['role'][0]),'R25_VMM_ROLE_SHA256':sha(after['role']),
               'R25_VMM_SERVICE_SHA256':sha(after['vmm_service.py'])}
    must(set(updates)<=old.keys() and not set(additions)&old.keys(),'handoff_existing_extension_or_missing_binding')
    lines=[line.split('=',1)[0]+'='+updates[line.split('=',1)[0]] if line.split('=',1)[0] in updates else line for line in before.decode().splitlines()]
    return ('\n'.join(lines+[key+'='+value for key,value in additions.items()])+'\n').encode()



def verify_baseline_controls(rt,old,sources):
    must(sha(old['lifecycle'])==BASE_LIFECYCLE and old['publisher-guard']==old['operation-guard'],'installed_control_baseline')
    policy=json_read(rt.preserved()['policy'],rt.private)
    if policy['upgrade']['core_followup'].get('schema')=='R25_MANAGED_VMM_CORE_FOLLOWUP_V1':
        # The bounded managed Core binding must already be installed and its
        # guard must be the identical source from this formal extension bundle.
        # An arbitrary policy hash is never an extension installation baseline.
        active=json_read(rt.preserved()['original-controller-active'],rt.private)
        prior=json_read(rt.root/'runtime/core-publications/controller-upgrades'/digest(active.get('approval_sha256'))/'approval.json',rt.private,active['approval_sha256'])
        must(prior.get('schema')=='R25_MANAGED_VMM_CORE_FOLLOWUP_BINDING_V1' and
             sha(old['operation-guard'])==sha(sources['core_release_guard.py'])==prior['files']['core_release_guard.py']['after_sha256'],
             'managed_core_formal_guard_baseline')
    else:must(sha(old['operation-guard'])==BASE_GUARD,'installed_control_baseline')

def prepare(rt, request_sha):
    request=json_read(rt.store/'REQUEST.json',rt.private,request_sha)
    must(set(request)=={'schema','deploy','review_evidence_sha256'} and request['schema']=='R25_VMM_CONTROLLER_REQUEST_V1','request_fields')
    review=json_read(rt.store/'REVIEW.json',rt.private,digest(request['review_evidence_sha256']))
    must(type(review)is dict and bool(review),'review_evidence_required')
    folder,sources=verify_bundle(rt,request['deploy'])
    with rt.lease():
        preserved=rt.require_context(); targets=rt.targets(); before={}
        for name,(path,owner,mode) in targets.items():
            before[name]=read(path,owner,mode) if path.exists() else None
            must(before[name]is not None if name in {'lifecycle','publisher-guard','operation-guard','handoff'} else before[name]is None,'installed_target_precondition')
        verify_baseline_controls(rt,before,sources)
        after={name:sources[name] for name in ('vmm_controller.py','vmm_lifecycle.py','vmm_service.py')}
        after.update({'publisher-guard':sources['core_release_guard.py'],'operation-guard':sources['core_release_guard.py'],
            'lifecycle':renderer(folder,sources,before['lifecycle']), 'role':encoded({'schema':'R25_VMM_ROLE_V1','enabled':False})})
        after['handoff']=render_handoff(before['handoff'],rt,after)
        plan={'schema':SCHEMA,'scope':'CONTROLLER_ONLY_DISABLED_ROLE','deploy':request['deploy'],
              'review_evidence_sha256':request['review_evidence_sha256'],'private_owner':list(rt.private),'controller_owner':list(rt.scripts),
              'preserved':preserved,'files':{name:{'before_sha256':sha(before[name]) if before[name]is not None else None,
                  'after_sha256':sha(after[name])} for name in targets}}
        raw=encoded(plan);p=rt.store/'plans'/digest(request_sha);rt.mkdir(p)
        for name,data in [('UNSIGNED_PLAN.json',raw),*[(name+'.after',value) for name,value in after.items()]]:
            dest=p/name
            if dest.exists():must(read(dest,rt.private)==data,'prepared_plan_conflict')
            else:rt.atomic(dest,data)
        return {'outcome':'PREPARED_UNSIGNED','plan_sha256':sha(raw),'request_sha256':request_sha,'plan_path':str(p/'UNSIGNED_PLAN.json')}


def validate_plan(rt, plan):
    must(type(plan)is dict and set(plan)=={'schema','scope','deploy','review_evidence_sha256','private_owner','controller_owner','preserved','files'} and
         plan['schema']==SCHEMA and plan['scope']=='CONTROLLER_ONLY_DISABLED_ROLE','plan_fields')
    must(plan['private_owner']==list(rt.private) and plan['controller_owner']==list(rt.scripts),'plan_owners')
    must(set(plan['files'])==set(rt.targets()) and set(plan['preserved'])==set(rt.preserved()),'plan_inventory')
    for entry in plan['files'].values():
        must(set(entry)=={'before_sha256','after_sha256'},'plan_file_fields')
        digest(entry['after_sha256'])
        if entry['before_sha256'] is not None:digest(entry['before_sha256'])
    for item in plan['preserved'].values():digest(item)
    digest(plan['review_evidence_sha256'])
    return plan


def load_plan(rt, ident, recover=False):
    digest(ident);folder=rt.store/'transactions'/ident
    path=folder/'approval.json' if recover and (folder/'approval.json').exists() else rt.store/'APPROVAL.json'
    plan=validate_plan(rt,json_read(path,rt.private,ident))
    review_path=folder/'review.json' if recover and (folder/'review.json').exists() else rt.store/'REVIEW.json'
    must(type(json_read(review_path,rt.private,plan['review_evidence_sha256']))is dict,'review_evidence')
    return plan,folder


def verify_files(rt,plan,mode,*,role_overrides=False,runtime=False,successor=None,revision=None, history=None):
    overrides=role_history(rt,plan,sha(encoded(plan))) if role_overrides else None
    if overrides:proof_read(history,rt.root/'runtime/config/vmm-service.json',rt.private,expected=overrides['service'])
    for name,(path,owner,permissions) in rt.targets().items():
        e=plan['files'][name]
        mapping={'vmm_controller.py':('files','vmm_controller.py'),'publisher-guard':('files','core_release_guard.py'),
                 'operation-guard':('operational','guard'),'handoff':('operational','handoff')}
        if successor is not None and name in mapping:
            group,key=mapping[name];e=successor[group][key]
        if revision is not None and name in revision['files']:e=revision['files'][name]
        if runtime and name=='handoff':
            folder=rt.store/'transactions'/sha(encoded(plan))
            expected=proof_read(history,folder/'after/handoff',rt.private,expected=plan['files'][name]['after_sha256'])
            if overrides:
                marker=proof_json(history,rt.store/'ROLE_ACTIVE.json',rt.private)
                expected=proof_read(history,role_transaction(rt,marker['approval_sha256'])/'handoff.after',rt.private,expected=overrides['handoff'])
            wanted=control_handoff_values(expected)
            if successor is not None:
                wanted.update(R25_CORE_RELEASE_GUARD_SHA256=successor['operational']['guard']['after_sha256'],
                              R25_VMM_CONTROLLER_SHA256=successor['files']['vmm_controller.py']['after_sha256'])
            if revision is not None:
                wanted.update(revision['handoff_controls'])
            must(control_handoff_values(proof_read(history,path,owner,permissions))==wanted,'runtime_handoff_control_drift')
            continue
        current=sha(proof_read(history,path,owner,permissions)) if path.exists() else None
        effective_mode='after' if successor is not None and name not in mapping else mode
        allowed={overrides[name] if overrides and name in overrides and not (successor is not None and name=='handoff') and not (revision is not None and name in revision['files']) else e['after_sha256']} if effective_mode=='after' else {e['before_sha256']} if effective_mode=='before' else set(e.values())
        must(current in allowed,'target_drift:'+name)


def before_after(rt,plan,folder,sources,bundle):
    old={}
    for name,(path,owner,mode) in rt.targets().items():
        previous=folder/'before'/name
        old[name]=(read(previous,rt.private,expected=plan['files'][name]['before_sha256']) if previous.exists()
                   else read(path,owner,mode,plan['files'][name]['before_sha256']) if plan['files'][name]['before_sha256'] else None)
    verify_baseline_controls(rt,old,sources)
    after={n:sources[n] for n in ('vmm_controller.py','vmm_lifecycle.py','vmm_service.py')}
    after.update({'publisher-guard':sources['core_release_guard.py'],'operation-guard':sources['core_release_guard.py'],
        'lifecycle':renderer(bundle,sources,old['lifecycle']),'role':encoded({'schema':'R25_VMM_ROLE_V1','enabled':False})})
    after['handoff']=render_handoff(old['handoff'],rt,after)
    must(all(sha(after[n])==plan['files'][n]['after_sha256'] for n in after),'approved_render_mismatch')
    return old,after


def journal(rt,folder,ident):
    value=json_read(folder/'journal.json',rt.private)
    must(set(value)=={'schema','approval_sha256','phase'} and value['schema']==SCHEMA and value['approval_sha256']==ident and value['phase']in PHASES,'journal_identity')
    return value


def preflight(rt,ident):
    plan,folder=load_plan(rt,ident);bundle,sources=verify_bundle(rt,plan['deploy'])
    with rt.lease():
        rt.require_context(plan['preserved']);verify_files(rt,plan,'before')
        before_after(rt,plan,folder,sources,bundle)
    return {'outcome':'PREFLIGHT_PASS','approval_sha256':ident,'enabled':False}


def bind(rt,ident,*,fault=None):
    plan,folder=load_plan(rt,ident);bundle,sources=verify_bundle(rt,plan['deploy'])
    # All identity/scope checks before any operational pause.
    rt.require_context(plan['preserved'])
    if (folder/'journal.json').exists():
        phase=journal(rt,folder,ident)['phase']
        if phase=='INSTALLED':
            verify_files(rt,plan,'after');return {'outcome':'ALREADY_INSTALLED','enabled':False}
        must(phase in {'PREPARED','RESTORED'},'recover_original_transaction_required')
    verify_files(rt,plan,'before');old,after=before_after(rt,plan,folder,sources,bundle)
    safe_to_resume=False
    try:
        rt.supervise('stop')
        with rt.lease():
            rt.require_context(plan['preserved']);verify_files(rt,plan,'before')
            rt.mkdir(folder/'before');rt.mkdir(folder/'after')
            for name,raw in after.items():
                target=folder/'after'/name
                if target.exists():must(read(target,rt.private)==raw,'after_snapshot_drift')
                else:rt.atomic(target,raw)
            for name,raw in old.items():
                if raw is None:continue
                path=folder/'before'/name
                if path.exists():must(read(path,rt.private)==raw,'preimage_drift')
                else:rt.atomic(path,raw)
            for name,raw in [('approval.json',encoded(plan)),('review.json',read(rt.store/'REVIEW.json',rt.private,expected=plan['review_evidence_sha256']))]:
                path=folder/name
                if path.exists():must(read(path,rt.private)==raw,'transaction_record_drift')
                else:rt.atomic(path,raw)
            rt.write_state(folder/'journal.json',{'schema':SCHEMA,'approval_sha256':ident,'phase':'PREPARED'})
            active=rt.store/'ACTIVE.json'
            if active.exists():must(json_read(active,rt.private)=={'schema':SCHEMA,'approval_sha256':ident},'another_vmm_transaction')
            else:rt.atomic(active,encoded({'schema':SCHEMA,'approval_sha256':ident}))
            rt.write_state(folder/'journal.json',{'schema':SCHEMA,'approval_sha256':ident,'phase':'INSTALL_INTENT'})
            try:
                for name,(path,owner,mode) in rt.targets().items():
                    rt.atomic(path,after[name],before=plan['files'][name]['before_sha256'],owner=owner,mode=mode)
                    if fault:fault(name)
                rt.require_context(plan['preserved']);verify_files(rt,plan,'after')
                rt.write_state(folder/'journal.json',{'schema':SCHEMA,'approval_sha256':ident,'phase':'INSTALLED'})
                safe_to_resume=True
            except BaseException:
                rt.write_state(folder/'journal.json',{'schema':SCHEMA,'approval_sha256':ident,'phase':'RECOVERY_REQUIRED'})
                raise
    except BaseException:
        try:
            rt.require_context(plan['preserved']);verify_files(rt,plan,'before');safe_to_resume=True
        except (Refused,OSError,ValueError,KeyError):pass
        raise
    finally:
        if safe_to_resume:rt.supervise('start')
    return {'outcome':'INSTALLED','approval_sha256':ident,'enabled':False}


def recover(rt,ident,*,rollback=False):
    digest(ident);folder=rt.store/'transactions'/ident
    if not (folder/'journal.json').exists():return {'outcome':'NOT_STARTED'}
    plan,folder=load_plan(rt,ident,True);verify_bundle(rt,plan['deploy']);phase=journal(rt,folder,ident)['phase']
    rt.require_context(plan['preserved'],runtime=phase=='INSTALLED' and not rollback)
    if phase=='INSTALLED' and not rollback:
        verify_files(rt,plan,'after',role_overrides=True);rt.supervise('start');return {'outcome':'ALREADY_INSTALLED_SUPERVISION_RESTORED'}
    if rollback:
        must(phase=='INSTALLED','rollback_requires_installed');require_role_stopped(rt)
        must(not (rt.store/'ROLE_ACTIVE.json').exists(),'restore_role_binding_first')
        rt.supervise('stop')
    if phase=='RESTORED':verify_files(rt,plan,'before');rt.supervise('start');return {'outcome':'ALREADY_RESTORED'}
    verify_files(rt,plan,'mixed')
    # Original supported stop entry can validate mixed lifecycle metadata only
    # after restoring handoff/lifecycle as a consistent pair under this lease;
    # binding already stopped supervision. Refuse a live watchdog, do not kill it.
    with rt.lease():
        rt.require_context(plan['preserved']);verify_files(rt,plan,'mixed');rt.require_watchdog_stopped()
        rt.write_state(folder/'journal.json',{'schema':SCHEMA,'approval_sha256':ident,'phase':'RESTORE_INTENT'})
        for name,(path,owner,mode) in reversed(list(rt.targets().items())):
            e=plan['files'][name];current=sha(read(path,owner,mode)) if path.exists() else None
            if current==e['before_sha256']:continue
            if e['before_sha256'] is None:
                read(path,owner,mode,e['after_sha256']);path.unlink()
                fd=os.open(path.parent,os.O_DIRECTORY|os.O_NOFOLLOW)
                try:os.fsync(fd)
                finally:os.close(fd)
            else:rt.atomic(path,read(folder/'before'/name,rt.private,expected=e['before_sha256']),before=e['after_sha256'],owner=owner,mode=mode)
        verify_files(rt,plan,'before');rt.require_context(plan['preserved'])
        rt.write_state(folder/'journal.json',{'schema':SCHEMA,'approval_sha256':ident,'phase':'RESTORED'})
    rt.supervise('start')
    return {'outcome':'RESTORED','approval_sha256':ident}


CORE_SUCCESSOR_SCHEMA = 'R25_MANAGED_VMM_CORE_SUCCESSOR_BINDING_V1'
CORE_SUCCESSOR_ACTIVE_SCHEMA = 'R25_VMM_CORE_SUCCESSOR_ACTIVE_V1'


def core_successor_paths(rt):
    """Fixed existing private state; never candidate-selected paths."""
    return {'overlay-active':rt.store/'ACTIVE.json','role-active':rt.store/'ROLE_ACTIVE.json',
            'role':rt.root/'runtime/config/vmm-role.json','service':rt.root/'runtime/config/vmm-service.json',
            'token':rt.root/'runtime/config/vmm-token','lifecycle-state':rt.root/'runtime/vmm/lifecycle.json',
            'gate':rt.root/'runtime/vmm/gate.json'}


def core_successor_base(rt, binding):
    fields={'deploy','overlay_approval_sha256','role_approval_sha256','preserved','control_active_sha256'}
    must(type(binding)is dict and set(binding)==fields and set(binding['preserved'])==set(core_successor_paths(rt)),
         'core_successor_vmm_fields')
    for item in binding['preserved'].values():digest(item)
    digest(binding['control_active_sha256'])
    ident=digest(binding['overlay_approval_sha256']);folder=rt.store/'transactions'/ident
    must(json_read(rt.store/'ACTIVE.json',rt.private,binding['preserved']['overlay-active'])==
         {'schema':SCHEMA,'approval_sha256':ident},'core_successor_overlay_active')
    plan=validate_plan(rt,json_read(folder/'approval.json',rt.private,ident))
    verify_bundle(rt,plan['deploy']);json_read(folder/'review.json',rt.private,plan['review_evidence_sha256'])
    must(journal(rt,folder,ident)['phase']=='INSTALLED','core_successor_overlay_not_installed')
    roleid=digest(binding['role_approval_sha256'])
    must(json_read(rt.store/'ROLE_ACTIVE.json',rt.private,binding['preserved']['role-active'])==
         {'schema':ROLE_BINDING_SCHEMA,'approval_sha256':roleid},'core_successor_role_active')
    overrides=role_history(rt,plan,ident,roleid)
    must(overrides is not None and all(overrides[k]==binding['preserved'][k] for k in ('role','service')),
         'core_successor_role_binding')
    return plan,overrides


def capture_core_successor(rt,deploy):
    """Unsigned snapshot for one managed-Core successor; no lifecycle mutation."""
    must(not (rt.store/'CORE_SUCCESSOR_ACTIVE.json').exists(),'core_successor_already_bound')
    _,sources=verify_bundle(rt,deploy)
    active=json_read(rt.store/'ACTIVE.json',rt.private);ident=digest(active.get('approval_sha256'))
    plan=validate_plan(rt,json_read(rt.store/'transactions'/ident/'approval.json',rt.private,ident))
    rt.require_context(plan['preserved'],runtime=True);rt.require_context()
    verify_files(rt,plan,'after',role_overrides=True,runtime=True)
    policy=json_read(rt.preserved()['policy'],rt.private)
    must(policy['upgrade']['core_followup'].get('schema')=='R25_MANAGED_VMM_CORE_FOLLOWUP_V1',
         'core_successor_managed_baseline_required')
    marker=json_read(rt.store/'ROLE_ACTIVE.json',rt.private)
    binding={'deploy':deploy,'overlay_approval_sha256':ident,'role_approval_sha256':digest(marker.get('approval_sha256')),
             'preserved':{name:sha(read(path,rt.private)) for name,path in core_successor_paths(rt).items()},
             'control_active_sha256':sha(read(rt.preserved()['original-controller-active'],rt.private))}
    core_successor_base(rt,binding);require_core_successor_stopped(rt)
    # Lifecycle/model wrappers remain byte-identical to their reviewed overlay.
    for name in ('vmm_lifecycle.py','vmm_service.py'):
        must(sha(sources[name])==plan['files'][name]['after_sha256'],'core_successor_unrelated_extension_change')
    return binding


def require_core_successor_stopped(rt):
    require_role_stopped(rt)
    state=json_read(rt.root/'runtime/vmm/lifecycle.json',rt.private)
    gate=json_read(rt.root/'runtime/vmm/gate.json',rt.private)
    role=json_read(rt.root/'runtime/config/vmm-role.json',rt.private)
    must(role.get('enabled')is False and state.get('enabled')is False and state.get('desired')=='STOPPED' and
         state.get('process')is None and gate.get('mode')=='CLOSED','core_successor_disabled_stopped_closed')


def verify_core_successor(rt,plan,phase='before',*,runtime=False,revision=None, history=None):
    """Validate original overlay plus a new immutable Core binding proof.

    Runtime checks intentionally leave legitimate application transactions and
    later lifecycle state to their existing guards. Binding checks freeze the
    disabled state and ledgers, including after a partially written controller.
    """
    must(type(plan)is dict and plan.get('schema')==CORE_SUCCESSOR_SCHEMA and phase in {'before','mixed','after'},
         'core_successor_plan_schema')
    binding=plan['vmm'];base,overrides=core_successor_base(rt,binding)
    _,sources=verify_bundle(rt,binding['deploy'])
    must(all(binding['deploy'].get(k)==plan['deploy'].get(k) for k in ('repository','ref','commit','run_id','run_attempt')),
         'core_successor_bundle_provenance')
    must(plan['files']['vmm_controller.py']['before_sha256']==base['files']['vmm_controller.py']['after_sha256'] and
         plan['files']['vmm_controller.py']['after_sha256']==sha(sources['vmm_controller.py']) and
         plan['files']['core_release_guard.py']['before_sha256']==base['files']['publisher-guard']['after_sha256'] and
         plan['operational']['guard']['before_sha256']==base['files']['operation-guard']['after_sha256'] and
         plan['files']['core_release_guard.py']['after_sha256']==plan['operational']['guard']['after_sha256']==sha(sources['core_release_guard.py']),
         'core_successor_control_identity')
    for name in ('vmm_lifecycle.py','vmm_service.py'):
        must(sha(sources[name])==base['files'][name]['after_sha256'],'core_successor_unrelated_extension_change')
    for name,path in core_successor_paths(rt).items():
        if runtime and name in {'lifecycle-state','gate'}:continue
        expected=(revision['files']['role']['after_sha256'] if revision is not None and name=='role' else binding['preserved'][name])
        proof_read(history,path,rt.private,expected=expected)
    if not runtime:require_core_successor_stopped(rt)
    before=plan['operational']['policy']['before_sha256'];after=plan['operational']['policy']['after_sha256']
    must(base['preserved']['policy']==before and base['preserved']['original-controller-active']==binding['control_active_sha256'],
         'core_successor_original_context')
    policy=proof_read(history,rt.preserved()['policy'],rt.private)
    must(sha(policy) in ({before} if phase=='before' else {after} if phase=='after' else {before,after}),
         'core_successor_policy_state')
    corestore=rt.root/'runtime/core-publications';ident=sha(encoded(plan));folder=corestore/'controller-upgrades'/ident
    active=proof_read(history,rt.preserved()['original-controller-active'],rt.private)
    newactive={'schema':'R25_CORE_CONTROLLER_UPGRADE_ACTIVE_V1','approval_sha256':ident}
    if sha(active)==binding['control_active_sha256']:
        must(phase!='after','core_successor_controller_active_drift');original=active
    else:
        must(phase!='before' and proof_json(history,rt.preserved()['original-controller-active'],rt.private,sha(active))==newactive,'core_successor_controller_active_drift')
        original=proof_read(history,folder/'before/CONTROL_UPGRADE_ACTIVE.json',rt.private,expected=binding['control_active_sha256'])
    prior=json.loads(original);priorid=digest(prior.get('approval_sha256'))
    must(prior=={'schema':'R25_CORE_CONTROLLER_UPGRADE_ACTIVE_V1','approval_sha256':priorid},'core_successor_original_controller_active')
    oldfolder=corestore/'controller-upgrades'/priorid
    oldplan=proof_json(history,oldfolder/'approval.json',rt.private,priorid);oldjournal=proof_json(history,oldfolder/'journal.json',rt.private)
    must(oldplan.get('schema')=='R25_MANAGED_VMM_CORE_FOLLOWUP_BINDING_V1' and
         oldplan.get('operational',{}).get('policy',{}).get('after_sha256')==before and
         oldjournal.get('phase')=='INSTALLED' and oldjournal.get('approval_sha256')==priorid,
         'core_successor_original_controller_proof')
    verify_files(rt,base,phase,role_overrides=True,runtime=runtime,successor=plan,revision=revision,history=history)
    return base


def applied_core_successor(rt,value,handoff,*,revision=None, history=None):
    marker=proof_json(history,rt.store/'CORE_SUCCESSOR_ACTIVE.json',rt.private);ident=digest(marker.get('approval_sha256'))
    must(marker=={'schema':CORE_SUCCESSOR_ACTIVE_SCHEMA,'approval_sha256':ident},'core_successor_marker')
    folder=rt.root/'runtime/core-publications/controller-upgrades'/ident
    plan=proof_json(history,folder/'approval.json',rt.private,ident)
    proof_json(history,folder/'review.json',rt.private,plan['review_evidence_sha256'])
    record=proof_json(history,folder/'journal.json',rt.private)
    must(record.get('schema')==CORE_SUCCESSOR_SCHEMA and record.get('approval_sha256')==ident and
         record.get('phase') in {'VERIFY_INTENT','INSTALLED'},'core_successor_not_installed')
    must(proof_json(history,rt.preserved()['original-controller-active'],rt.private)==
         {'schema':'R25_CORE_CONTROLLER_UPGRADE_ACTIVE_V1','approval_sha256':ident},'core_successor_controller_pointer')
    base=verify_core_successor(rt,plan,'after',runtime=True,revision=revision,history=history)
    must(proof_json(history,rt.preserved()['policy'],rt.private,plan['operational']['policy']['after_sha256'])==value,'core_successor_policy_argument')
    must(handoff==env_values(proof_read(history,rt.targets()['handoff'][0],rt.private)),'core_successor_handoff_argument')
    must(value.get('upgrade',{}).get('core_followup',{}).get('schema')=='R25_MANAGED_VMM_CORE_SUCCESSOR_V1' and
         value['controllers']['lifecycle_adapter.py']==base['files']['lifecycle']['before_sha256'] and
         value['controllers']['core_release_guard.py']==plan['operational']['guard']['after_sha256'] and
         value['runtime_modules']['core_release_guard.py']==plan['files']['core_release_guard.py']['after_sha256'],
         'core_successor_policy_controls')
    result=copy.deepcopy(value);result['controllers']['lifecycle_adapter.py']=base['files']['lifecycle']['after_sha256']
    return result


def apply_policy_overlay(value, handoff, root=ROOT, *, fixture_runtime=None):
    """Verified effective control hashes; never rewrite original policy/records."""
    if 'R25_VMM_CONTROLLER' not in handoff:return value
    rt=fixture_runtime or Runtime(root,LOCK)
    must(handoff['R25_VMM_CONTROLLER']==str(rt.targets()['vmm_controller.py'][0]),'overlay_controller_path')
    controller=read(rt.targets()['vmm_controller.py'][0],rt.private,expected=digest(handoff.get('R25_VMM_CONTROLLER_SHA256')))
    if value.get('upgrade',{}).get('core_followup',{}).get('schema') in {
            'R25_ASSISTANT_ILLUSTRATION_CORE_PUBLICATION_V1', 'R25_ASSISTANT_ILLUSTRATION_CORE_SUCCESSOR_V1'}:
        return applied_assistant_rollout(rt,value,handoff,controller)
    if (rt.store/'COMMUNITY_CODE_PUBLICATION_ACTIVE.json').exists():return applied_code_publication(rt,value,handoff)
    if (rt.store/'REFERENCE_PUBLICATION_ACTIVE.json').exists():return applied_reference_publication(rt,value,handoff)
    if (rt.store/'STUDIO_PUBLICATION_ACTIVE.json').exists():return applied_studio_publication(rt,value,handoff)
    if (rt.store/'COMMUNITY_SUPERVISION_ACTIVE.json').exists():return applied_community_supervision(rt,value,handoff)
    if (rt.store/'KNOWLEDGE_PUBLICATION_ACTIVE.json').exists():return applied_knowledge_publication(rt,value,handoff)
    if (rt.store/'CATALOG_VISIBILITY_ACTIVE.json').exists():return applied_catalog_visibility(rt,value,handoff)
    if (rt.store/'CORE_PUBLICATION_REPAIR_ACTIVE.json').exists():return applied_publication_repair(rt,value,handoff)
    if (rt.store/'CORE_PUBLICATION_SUCCESSOR_ACTIVE.json').exists():return applied_publication_successor(rt,value,handoff)
    if (rt.store/'CORE_PUBLICATION_ACTIVE.json').exists():return applied_core_publication(rt,value,handoff)
    if (rt.store/'MODULE_REVISION_ACTIVE.json').exists():return applied_module_revision(rt,value,handoff)
    if (rt.store/'CORE_SUCCESSOR_ACTIVE.json').exists():return applied_core_successor(rt,value,handoff)
    active=json_read(rt.store/'ACTIVE.json',rt.private);ident=digest(active.get('approval_sha256'))
    must(active=={'schema':SCHEMA,'approval_sha256':ident},'overlay_active')
    folder=rt.store/'transactions'/ident
    plan=validate_plan(rt,json_read(folder/'approval.json',rt.private,expected=ident));verify_bundle(rt,plan['deploy'])
    json_read(folder/'review.json',rt.private,expected=plan['review_evidence_sha256'])
    must(journal(rt,folder,ident)['phase']=='INSTALLED','overlay_not_installed')
    rt.require_context(plan['preserved'],runtime=True);verify_files(rt,plan,'after',role_overrides=True,runtime=True)
    must(sha(controller)==plan['files']['vmm_controller.py']['after_sha256'],'overlay_self_identity')
    must(sha(read(rt.preserved()['policy'],rt.private))==plan['preserved']['policy'],'overlay_policy_drift')
    result=copy.deepcopy(value)
    must(result['controllers']['lifecycle_adapter.py']==plan['files']['lifecycle']['before_sha256'] and
         result['controllers']['core_release_guard.py']==plan['files']['operation-guard']['before_sha256'] and
         result['runtime_modules']['core_release_guard.py']==plan['files']['publisher-guard']['before_sha256'],'overlay_base_control_bindings')
    result['controllers']['lifecycle_adapter.py']=plan['files']['lifecycle']['after_sha256']
    result['controllers']['core_release_guard.py']=plan['files']['operation-guard']['after_sha256']
    result['runtime_modules']['core_release_guard.py']=plan['files']['publisher-guard']['after_sha256']
    return result


def control_handoff_values(raw):
    values=env_values(raw)
    return {k:v for k,v in values.items() if k.startswith('R25_VMM_') or
            k in {'R25_LIFECYCLE_ADAPTER_SHA256','R25_CORE_RELEASE_GUARD_SHA256'}}


ROLE_BINDING_SCHEMA = 'R25_VMM_ROLE_BINDING_PLAN_V1'


def validate_role_documents(rt, role, service, service_sha, script_sha):
    keys={'schema','enabled','service_binding','service_binding_sha256','service_script_sha256',
          'interpreter','interpreter_sha256','restart_limit','startup_seconds','stop_seconds'}
    must(type(role)is dict and set(role)==keys and role['schema']=='R25_VMM_ROLE_V1' and role['enabled']is False,'role_binding_fields')
    must(role['service_binding']==str(rt.root/'runtime/config/vmm-service.json') and
         role['service_binding_sha256']==service_sha and role['service_script_sha256']==script_sha,'role_service_identity')
    must(role['interpreter']=='/root/autodl-tmp/auralink/micromamba/envs/auralink-ai/bin/python','role_interpreter')
    digest(role['interpreter_sha256'])
    for key,minimum,maximum in [('restart_limit',0,3),('startup_seconds',1,900),('stop_seconds',1,30)]:
        must(type(role[key])is int and minimum<=role[key]<=maximum,'role_finite_limits')
    required={'schema','host','port','legacy_commit','legacy_hashes','source_root','token_file','state_dir',
              'output_root','checkpoint','musicgen_path','model_assets'}
    must(type(service)is dict and required<=set(service)<=required|{'cuda_visible_devices'},'service_binding_fields')
    must(service['schema']=='R25_VMM_SERVICE_BINDING_V1' and service['host']=='127.0.0.1' and service['port']==5001 and
         service['legacy_commit']=='b115f0724e16f16128563dc996c5a10082783074' and
         service['legacy_hashes']=={'VMM/app.py':'d604e9e11943607593916f772c26bef6ba4d2014753d1d4ef9eff6a560e44f22',
             'VMM/duration_contract.py':'481f9bfb54ca2c3e94d70dc2520846112aad430d7ea6db9501cc83c3372b1e9f',
             'CLIP/clip/clip.py':'9540f200fbf8145479fa655382a56dab048d238cc698b9cbd8df3b6d86d3f1b6'},'service_legacy_identity')
    must(service['source_root']=='/root/autodl-tmp/auralink' and service['state_dir']==str(rt.root/'runtime/vmm') and
         service['token_file']==str(rt.root/'runtime/config/vmm-token') and
         service['output_root']=='/root/autodl-tmp/auralink/backend/temp_uploads' and
         service['checkpoint']=='/root/autodl-tmp/auralink/VMM/models/final_model.pth' and
         service['musicgen_path']=='/root/autodl-tmp/auralink/VMM/models/musicgen-small','service_fixed_paths')
    if 'cuda_visible_devices' in service:must(type(service['cuda_visible_devices'])is str and re.fullmatch('[0-9]+(?:,[0-9]+)*',service['cuda_visible_devices']),'device_binding')
    assets=service['model_assets'];must(type(assets)is list and len(assets)==8,'model_asset_inventory')
    names=set()
    for item in assets:
        must(type(item)is dict and set(item)=={'path','sha256'},'model_asset_fields');digest(item['sha256']);names.add(item['path'])
    expected={service['musicgen_path']+'/'+x for x in ('compression_state_dict.bin','state_dict.bin','config.json','spiece.model','tokenizer.json','tokenizer_config.json')}|{service['checkpoint'],'/root/.cache/clip/ViT-B-32.pt'}
    must(names==expected,'model_asset_paths')
    must(next(x['sha256'] for x in assets if x['path']=='/root/.cache/clip/ViT-B-32.pt')=='40d365715913c9da98579312b702a82c18be219cc2a73407c4526f58eba950af','clip_offline_binding')


def role_paths(rt):
    return {'role':rt.root/'runtime/config/vmm-role.json',
            'service':rt.root/'runtime/config/vmm-service.json','handoff':rt.root/'runtime/handoff-control.env'}


def role_transaction(rt,ident):
    return rt.store/'role-bindings'/digest(ident)


def validate_role_plan(rt,plan):
    fields={'schema','controller_approval_sha256','previous_role_approval_sha256','review_evidence_sha256','files'}
    must(type(plan)is dict and set(plan)==fields and plan['schema']==ROLE_BINDING_SCHEMA and set(plan['files'])==set(role_paths(rt)),'role_plan_fields')
    digest(plan['controller_approval_sha256']);digest(plan['review_evidence_sha256'])
    if plan['previous_role_approval_sha256']is not None:digest(plan['previous_role_approval_sha256'])
    for name,e in plan['files'].items():
        must(set(e)=={'before_sha256','after_sha256'},'role_plan_file')
        digest(e['after_sha256'])
        if e['before_sha256']is not None:digest(e['before_sha256'])
        else:must(name=='service','role_missing_preimage')
    return plan


def role_history(rt,baseplan,baseid,ident=None):
    active=rt.store/'ROLE_ACTIVE.json'
    if ident is None:
        if not active.exists():return None
        marker=json_read(active,rt.private);must(set(marker)=={'schema','approval_sha256'} and marker['schema']==ROLE_BINDING_SCHEMA,'role_active_fields');ident=digest(marker['approval_sha256'])
    seen=set();chain=[]
    while ident is not None:
        must(ident not in seen and len(seen)<32,'role_chain_cycle_or_limit');seen.add(ident)
        folder=role_transaction(rt,ident);plan=validate_role_plan(rt,json_read(folder/'approval.json',rt.private,ident))
        must(plan['controller_approval_sha256']==baseid,'role_controller_binding')
        j=json_read(folder/'journal.json',rt.private)
        must(j=={'schema':ROLE_BINDING_SCHEMA,'approval_sha256':ident,'phase':'INSTALLED'},'role_not_installed')
        json_read(folder/'review.json',rt.private,plan['review_evidence_sha256'])
        role=json_read(folder/'role.after',rt.private,plan['files']['role']['after_sha256']);service=json_read(folder/'service.after',rt.private,plan['files']['service']['after_sha256'])
        validate_role_documents(rt,role,service,plan['files']['service']['after_sha256'],baseplan['files']['vmm_service.py']['after_sha256'])
        old=read(folder/'handoff.before',rt.private,expected=plan['files']['handoff']['before_sha256'])
        value=env_values(old);must('R25_VMM_ROLE_SHA256'in value,'role_handoff_binding')
        updated=old.replace(('R25_VMM_ROLE_SHA256='+value['R25_VMM_ROLE_SHA256']+'\n').encode(),('R25_VMM_ROLE_SHA256='+plan['files']['role']['after_sha256']+'\n').encode())
        must(sha(updated)==plan['files']['handoff']['after_sha256'] and read(folder/'handoff.after',rt.private,expected=plan['files']['handoff']['after_sha256'])==updated,'role_handoff_other_changes')
        chain.append(plan);ident=plan['previous_role_approval_sha256']
    previous={'role':baseplan['files']['role']['after_sha256'],'handoff':baseplan['files']['handoff']['after_sha256'],'service':None}
    previous_hand=read(rt.store/'transactions'/baseid/'after/handoff',rt.private,expected=previous['handoff'])
    for plan in reversed(chain):
        must(all(plan['files'][k]['before_sha256']==previous[k] for k in ('role','service')),'role_chain_preimage')
        currentfolder=role_transaction(rt,sha(encoded(plan)))
        current_hand=read(currentfolder/'handoff.before',rt.private,expected=plan['files']['handoff']['before_sha256'])
        must(control_handoff_values(current_hand)==control_handoff_values(previous_hand),'role_chain_handoff_controls')
        previous_hand=read(currentfolder/'handoff.after',rt.private,expected=plan['files']['handoff']['after_sha256'])
        previous={k:plan['files'][k]['after_sha256'] for k in previous}
    return previous


def require_role_stopped(rt):
    state=rt.root/'runtime/vmm/lifecycle.json'
    if state.exists():
        value=json_read(state,rt.private)
        must(value.get('enabled')is False and value.get('desired')=='STOPPED','role_must_be_disabled_stopped')
        saved=value.get('process')
        if saved:
            pid=saved.get('pid');must(type(pid)is int and pid>1,'role_process_record')
            try:raw=(Path('/proc')/str(pid)/'stat').read_text();tail=raw[raw.rfind(')')+2:].split()
            except FileNotFoundError:tail=None
            must(tail is None or tail[0]=='Z','role_process_still_alive')
    gate=rt.root/'runtime/vmm/gate.json'
    if gate.exists():
        value=json_read(gate,rt.private)
        must(value.get('mode')=='CLOSED' and type(value.get('requests'))is dict and
             not any(x.get('state')=='DISPATCHED' or (x.get('state')=='UNKNOWN' and not x.get('acknowledged')) for x in value['requests'].values()),'role_dispatch_or_uncertainty_active')


def prepare_role(rt,request_sha):
    request=json_read(rt.store/'ROLE_REQUEST.json',rt.private,request_sha)
    must(set(request)=={'schema','controller_approval_sha256','review_evidence_sha256','role_sha256','service_sha256'} and
         request['schema']=='R25_VMM_ROLE_BINDING_REQUEST_V1','role_request')
    baseid=digest(request['controller_approval_sha256']);baseplan,_=load_plan(rt,baseid,True)
    must(journal(rt,rt.store/'transactions'/baseid,baseid)['phase']=='INSTALLED','controller_not_installed')
    verify_bundle(rt,baseplan['deploy']);json_read(rt.store/'REVIEW.json',rt.private,request['review_evidence_sha256'])
    role_raw=read(rt.store/'ROLE.next.json',rt.private,expected=request['role_sha256']);service_raw=read(rt.store/'SERVICE.next.json',rt.private,expected=request['service_sha256'])
    validate_role_documents(rt,json.loads(role_raw),json.loads(service_raw),sha(service_raw),baseplan['files']['vmm_service.py']['after_sha256'])
    with rt.lease():
        verify_files(rt,baseplan,'after',role_overrides=True,runtime=True);require_role_stopped(rt)
        before={key:read(path,rt.private) if path.exists() else None for key,path in role_paths(rt).items()}
        prior=json_read(rt.store/'ROLE_ACTIVE.json',rt.private)['approval_sha256'] if (rt.store/'ROLE_ACTIVE.json').exists() else None
        values=env_values(before['handoff']);oldline=('R25_VMM_ROLE_SHA256='+values['R25_VMM_ROLE_SHA256']+'\n').encode();must(before['handoff'].count(oldline)==1,'role_handoff_binding')
        after={'role':role_raw,'service':service_raw,'handoff':before['handoff'].replace(oldline,('R25_VMM_ROLE_SHA256='+sha(role_raw)+'\n').encode())}
        plan={'schema':ROLE_BINDING_SCHEMA,'controller_approval_sha256':baseid,'previous_role_approval_sha256':prior,
              'review_evidence_sha256':request['review_evidence_sha256'],'files':{key:{'before_sha256':sha(before[key]) if before[key]is not None else None,'after_sha256':sha(after[key])} for key in before}}
        folder=rt.store/'role-plans'/request_sha;rt.mkdir(folder)
        records={'UNSIGNED_PLAN.json':encoded(plan),**{key+'.after':raw for key,raw in after.items()}}
        for key,raw in before.items():
            if raw is not None:records[key+'.before']=raw
        for key,raw in records.items():
            path=folder/key
            if path.exists():must(read(path,rt.private)==raw,'role_prepared_conflict')
            else:rt.atomic(path,raw)
    return {'outcome':'ROLE_PREPARED_UNSIGNED','plan_sha256':sha(encoded(plan)),'plan_path':str(folder/'UNSIGNED_PLAN.json'),'request_sha256':request_sha}


def _bind_role(rt,ident,*,fault=None):
    plan=validate_role_plan(rt,json_read(rt.store/'ROLE_APPROVAL.json',rt.private,ident));folder=role_transaction(rt,ident)
    baseplan,_=load_plan(rt,plan['controller_approval_sha256'],True);verify_bundle(rt,baseplan['deploy'])
    paths=role_paths(rt);after={'role':read(rt.store/'ROLE.next.json',rt.private,expected=plan['files']['role']['after_sha256']),
        'service':read(rt.store/'SERVICE.next.json',rt.private,expected=plan['files']['service']['after_sha256'])}
    validate_role_documents(rt,json.loads(after['role']),json.loads(after['service']),sha(after['service']),baseplan['files']['vmm_service.py']['after_sha256'])
    review=read(rt.store/'REVIEW.json',rt.private,expected=plan['review_evidence_sha256'])
    with rt.lease():
        require_role_stopped(rt);verify_files(rt,baseplan,'after',role_overrides=True,runtime=True)
        if (folder/'journal.json').exists():
            j=json_read(folder/'journal.json',rt.private)
            must(j['phase'] in {'RESTORED','INSTALLED'},'recover_original_role_transaction')
            if j['phase']=='INSTALLED':return {'outcome':'ROLE_ALREADY_INSTALLED','enabled':False}
        current=json_read(rt.store/'ROLE_ACTIVE.json',rt.private)['approval_sha256'] if (rt.store/'ROLE_ACTIVE.json').exists() else None
        must(current==plan['previous_role_approval_sha256'],'role_active_drift')
        before={key:read(path,rt.private) if path.exists() else None for key,path in paths.items()}
        must(all((sha(raw)if raw is not None else None)==plan['files'][key]['before_sha256'] for key,raw in before.items()),'role_before_drift')
        old=env_values(before['handoff'])['R25_VMM_ROLE_SHA256'];after['handoff']=before['handoff'].replace(('R25_VMM_ROLE_SHA256='+old+'\n').encode(),('R25_VMM_ROLE_SHA256='+sha(after['role'])+'\n').encode())
        must(sha(after['handoff'])==plan['files']['handoff']['after_sha256'],'role_handoff_drift')
        rt.mkdir(folder)
        for key,raw in {'approval.json':encoded(plan),'review.json':review,**{k+'.after':x for k,x in after.items()},**{k+'.before':x for k,x in before.items() if x is not None}}.items():
            target=folder/key
            if target.exists():must(read(target,rt.private)==raw,'role_transaction_drift')
            else:rt.atomic(target,raw)
        rt.write_state(folder/'journal.json',{'schema':ROLE_BINDING_SCHEMA,'approval_sha256':ident,'phase':'INSTALL_INTENT'})
        try:
            for key,path in paths.items():
                rt.atomic(path,after[key],before=plan['files'][key]['before_sha256'])
                if fault:fault(key)
            rt.write_state(folder/'journal.json',{'schema':ROLE_BINDING_SCHEMA,'approval_sha256':ident,'phase':'INSTALLED'})
            rt.write_state(rt.store/'ROLE_ACTIVE.json',{'schema':ROLE_BINDING_SCHEMA,'approval_sha256':ident})
        except BaseException:
            rt.write_state(folder/'journal.json',{'schema':ROLE_BINDING_SCHEMA,'approval_sha256':ident,'phase':'RECOVERY_REQUIRED'});raise
    return {'outcome':'ROLE_INSTALLED_DISABLED','approval_sha256':ident,'enabled':False}


def _recover_role(rt,ident):
    folder=role_transaction(rt,ident)
    if not (folder/'journal.json').exists():return {'outcome':'ROLE_NOT_STARTED'}
    plan=validate_role_plan(rt,json_read(folder/'approval.json',rt.private,ident));baseplan,_=load_plan(rt,plan['controller_approval_sha256'],True)
    verify_bundle(rt,baseplan['deploy']);json_read(folder/'review.json',rt.private,plan['review_evidence_sha256'])
    with rt.lease():
        require_role_stopped(rt);rt.require_watchdog_stopped()
        j=json_read(folder/'journal.json',rt.private);must(j.get('schema')==ROLE_BINDING_SCHEMA and j.get('approval_sha256')==ident and j.get('phase')in PHASES,'role_journal')
        if j['phase']=='RESTORED':return {'outcome':'ROLE_ALREADY_RESTORED'}
        active=rt.store/'ROLE_ACTIVE.json';current=json_read(active,rt.private)['approval_sha256'] if active.exists() else None
        must(current in {ident,plan['previous_role_approval_sha256']},'role_recovery_active_drift')
        for key,path in role_paths(rt).items():
            observed=sha(read(path,rt.private)) if path.exists() else None;must(observed in set(plan['files'][key].values()),'role_foreign_drift')
        rt.write_state(folder/'journal.json',{'schema':ROLE_BINDING_SCHEMA,'approval_sha256':ident,'phase':'RESTORE_INTENT'})
        for key,path in role_paths(rt).items():
            e=plan['files'][key];observed=sha(read(path,rt.private)) if path.exists() else None
            if observed==e['before_sha256']:continue
            if e['before_sha256']is None:
                read(path,rt.private,expected=e['after_sha256']);path.unlink()
                fd=os.open(path.parent,os.O_DIRECTORY|os.O_NOFOLLOW)
                try:os.fsync(fd)
                finally:os.close(fd)
            else:rt.atomic(path,read(folder/(key+'.before'),rt.private,expected=e['before_sha256']),before=e['after_sha256'])
        if current==ident:
            if plan['previous_role_approval_sha256']is None:active.unlink()
            else:rt.write_state(active,{'schema':ROLE_BINDING_SCHEMA,'approval_sha256':plan['previous_role_approval_sha256']})
        rt.write_state(folder/'journal.json',{'schema':ROLE_BINDING_SCHEMA,'approval_sha256':ident,'phase':'RESTORED'})
    return {'outcome':'ROLE_RESTORED','approval_sha256':ident}



def bind_role(rt,ident,*,fault=None):
    plan=validate_role_plan(rt,json_read(rt.store/'ROLE_APPROVAL.json',rt.private,ident))
    baseplan,_=load_plan(rt,plan['controller_approval_sha256'],True)
    verify_bundle(rt,baseplan['deploy']);require_role_stopped(rt)
    try:
        rt.supervise('stop')
        result=_bind_role(rt,ident,fault=fault)
    except BaseException:
        folder=role_transaction(rt,ident)
        if (folder/'journal.json').exists():_recover_role(rt,ident)
        else:
            must(all((sha(read(path,rt.private)) if path.exists() else None)==plan['files'][key]['before_sha256']
                     for key,path in role_paths(rt).items()),'role_failed_stop_context_drift')
        rt.supervise('start');raise
    rt.supervise('start');return result


def recover_role(rt,ident):
    folder=role_transaction(rt,ident)
    if not (folder/'journal.json').exists():return {'outcome':'ROLE_NOT_STARTED'}
    require_role_stopped(rt)
    try:
        rt.supervise('stop')
        result=_recover_role(rt,ident)
    except BaseException:
        plan=validate_role_plan(rt,json_read(folder/'approval.json',rt.private,ident))
        if all((sha(read(path,rt.private)) if path.exists() else None)==plan['files'][key]['before_sha256']
               for key,path in role_paths(rt).items()):rt.supervise('start')
        raise
    rt.supervise('start');return result


MODULE_REVISION_SCHEMA = 'R25_VMM_MODULE_REVISION_V1'
MODULE_SUCCESSOR_SCHEMA = 'R25_VMM_MODULE_REVISION_V2'
REVISION_NAMES = ('vmm_controller.py', 'vmm_lifecycle.py', 'vmm_service.py', 'role', 'handoff')
CONTROLLER_FILES = tuple(sorted((
    'assistant_release.py','assistant_runtime.py','assistant_runtime_overlay.py','assistant_acceptance.py',
    'assistant_backup.py','upgrade_assistant_controller.py','ai_publish.py','ai_release_candidate.py',
    'ai_release_guard.py','ai_runtime.py','ai-baseline.json','control_overlay.py','core_acceptance.py',
    'core_publish.py','core_release_guard.py','core_runtime.py','core-release-candidate.py','core_business.py',
    'core_asset_sandbox.py','upgrade_core_controller.py','install_ai_controller.py','install_core_controller.py',
    'publisher_transaction.py','r25_storage.py','verify-r25-artifact.py')))


def revision_targets(rt):
    return {name: rt.targets()[name] for name in REVISION_NAMES}


def revision_preserved(rt):
    # These are read/hash assertions only. No recovery path writes these files.
    return {**rt.preserved(), **{name: path for name,path in core_successor_paths(rt).items() if name != 'role'},
            'core-successor-active': rt.store/'CORE_SUCCESSOR_ACTIVE.json',
            'lifecycle-adapter': rt.targets()['lifecycle'][0]}


def revision_preserved_read(rt,name,path,expected=None, history=None):
    if name=='lifecycle-adapter':
        _,owner,mode=rt.targets()['lifecycle']
        return proof_read(history,path,owner,mode,expected)
    return proof_read(history,path,rt.private,expected=expected)


def revision_bundles(rt, extension, controller):
    folder,sources=verify_bundle(rt,extension)
    must(type(controller)is dict and set(controller)==set(extension),'revision_controller_fields')
    must(all(controller[k]==extension[k] for k in ('repository','ref','commit','run_id','run_attempt')),
         'revision_same_formal_run')
    location=rt.root/'operations/r25-controller-candidates'/controller['commit']
    raw=read(location/'r25-controller.zip',rt.private,expected=controller['archive_sha256'])
    manifest=json_read(location/'r25-controller-manifest.json',rt.private,controller['manifest_sha256'])
    must(set(manifest)=={'schema','repository','ref','commit','run_id','run_attempt','status','installation_performed','archive','files'}
         and manifest['schema']==1 and manifest['status']=='NOT_DEPLOYED' and manifest['installation_performed'] is False
         and all(manifest[k]==controller[k] for k in ('repository','ref','commit','run_id','run_attempt')),
         'revision_controller_manifest')
    must(manifest['archive']=={'name':'r25-controller.zip','bytes':len(raw),'sha256':controller['archive_sha256']},
         'revision_controller_archive')
    records=manifest['files']
    must(type(records)is list and [x.get('path') for x in records]==list(CONTROLLER_FILES),'revision_controller_inventory')
    payload={}
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        must(archive.namelist()==list(CONTROLLER_FILES),'revision_controller_zip_inventory')
        for item in records:
            must(set(item)=={'path','bytes','sha256'} and type(item['bytes'])is int and 0<item['bytes']<=1024*1024,
                 'revision_controller_member')
            name=item['path'];body=archive.read(name)
            must(len(body)==item['bytes'] and sha(body)==digest(item['sha256']),'revision_controller_member_hash')
            must(read(location/name,rt.private,expected=item['sha256'])==body,'revision_controller_extracted_hash')
            payload[name]=body
    rebuilt=io.BytesIO()
    with zipfile.ZipFile(rebuilt,'w',compression=zipfile.ZIP_STORED) as archive:
        for name in CONTROLLER_FILES:
            info=zipfile.ZipInfo(name,date_time=(1980,1,1,0,0,0));info.create_system=3
            info.external_attr=(stat.S_IFREG|0o600)<<16;archive.writestr(info,payload[name])
    must(raw==rebuilt.getvalue(),'revision_controller_canonical_zip')
    must(sha(payload['upgrade_assistant_controller.py'])==controller['tool_sha256']
         and payload['core_release_guard.py']==sources['core_release_guard.py'],'revision_paired_guard')
    must(not (location/'__pycache__').exists() and not any(location.glob('*.py[co]')),'revision_bundle_bytecode')
    return folder,sources


def revision_stopped(rt):
    require_core_successor_stopped(rt)
    # No port probing, model import or health/generation calls. Refuse any
    # listener, including one not described by the managed process record.
    for name in ('tcp','tcp6'):
        for line in (Path('/proc/net')/name).read_text().splitlines()[1:]:
            parts=line.split()
            must(not (parts[3]=='0A' and int(parts[1].rsplit(':',1)[1],16)==5001),'revision_port_occupied')


def revision_apps_committed(rt):
    for kind in ('core','ai'):
        store=rt.root/f'runtime/{kind}-publications'
        for name in ('CURRENT.json','ACTIVE.json'):
            if name=='ACTIVE.json' and not (store/name).exists():continue
            tx=json_read(store/name,rt.private).get('transaction_id');digest(tx,32)
            phase=json_read(store/'transactions'/tx/'journal.json',rt.private).get('phase')
            must(phase=='COMMITTED' if name=='CURRENT.json' else phase in {'COMMITTED','RESTORED'},'revision_application_active')
    backup=rt.root/'runtime/assistant-backups/assistant-daily-v1/ACTIVE.json'
    if backup.exists():
        day=json_read(backup,rt.private).get('day')
        must(type(day)is str and re.fullmatch('20[0-9]{2}-[0-9]{2}-[0-9]{2}',day),'revision_backup_day')
        must(json_read(backup.parent/'runs'/(day+'.json'),rt.private).get('phase') in
             {'COMMITTED','FAILED_RESUMED','RECOVERED_WITHOUT_REPLAY','PURGED'},'revision_backup_active')


def revision_base(rt, expected=None):
    marker=json_read(rt.store/'CORE_SUCCESSOR_ACTIVE.json',rt.private)
    ident=digest(marker.get('approval_sha256'))
    must(marker=={'schema':CORE_SUCCESSOR_ACTIVE_SCHEMA,'approval_sha256':ident}
         and (expected is None or expected==ident),'revision_successor_identity')
    folder=rt.root/'runtime/core-publications/controller-upgrades'/ident
    record=json_read(folder/'journal.json',rt.private)
    must(record.get('schema')==CORE_SUCCESSOR_SCHEMA and record.get('approval_sha256')==ident
         and record.get('phase')=='INSTALLED','revision_successor_not_installed')
    return ident


def revision_render(rt, before, sources, history=None):
    # Only these module identities may change. Endpoint, token, model policy,
    # service binding, original lifecycle adapter and guards stay byte-identical.
    for name in ('publisher-guard','operation-guard'):
        path,owner,mode=rt.targets()[name]
        must(proof_read(history,path,owner,mode)==sources['core_release_guard.py'],'revision_guard_must_be_unchanged')
    role=json.loads(before['role']);service=proof_json(history,rt.root/'runtime/config/vmm-service.json',rt.private)
    validate_role_documents(rt,role,service,sha(proof_read(history,rt.root/'runtime/config/vmm-service.json',rt.private)),sha(before['vmm_service.py']))
    role['service_script_sha256']=sha(sources['vmm_service.py'])
    after={name:sources[name] for name in REVISION_NAMES[:3]};after['role']=encoded(role)
    updates={'R25_VMM_CONTROLLER_SHA256':sha(after['vmm_controller.py']),
             'R25_VMM_LIFECYCLE_SHA256':sha(after['vmm_lifecycle.py']),
             'R25_VMM_SERVICE_SHA256':sha(after['vmm_service.py']),'R25_VMM_ROLE_SHA256':sha(after['role'])}
    values=env_values(before['handoff']);raw=before['handoff']
    for key,value in updates.items():
        must(key in values,'revision_missing_handoff_binding')
        line=(key+'='+values[key]+'\n').encode();must(raw.count(line)==1,'revision_handoff_line')
        raw=raw.replace(line,(key+'='+value+'\n').encode())
    after['handoff']=raw
    return after,updates


def revision_transaction(rt,ident):
    return rt.store/'module-revisions'/digest(ident)


def revision_validate(rt,plan):
    fields={'schema','scope','deploy','controller_deploy','review_evidence_sha256',
            'core_successor_approval_sha256','private_owner','controller_owner','files','preserved','handoff_controls'}
    successor=type(plan)is dict and plan.get('schema')==MODULE_SUCCESSOR_SCHEMA
    if successor:fields.add('previous_revision')
    must(type(plan)is dict and set(plan)==fields and
         ((plan['schema']==MODULE_REVISION_SCHEMA and plan['scope']=='V2_ACCEPTANCE_MODULES_ONLY_DISABLED_CLOSED') or
          (successor and plan['scope']=='SUCCESSOR_MODULES_ONLY_DISABLED_CLOSED')), 'revision_plan_fields')
    must(plan['private_owner']==list(rt.private) and plan['controller_owner']==list(rt.scripts)
         and set(plan['files'])==set(REVISION_NAMES) and set(plan['preserved'])==set(revision_preserved(rt)),
         'revision_plan_inventory')
    for entry in plan['files'].values():
        must(set(entry)=={'before_sha256','after_sha256'},'revision_file_fields')
        for value in entry.values():digest(value)
    for value in plan['preserved'].values():digest(value)
    digest(plan['review_evidence_sha256']);digest(plan['core_successor_approval_sha256'])
    if successor:
        prior=plan['previous_revision']
        must(type(prior)is dict and set(prior)=={'approval_sha256','marker','proof_hashes'},'revision_previous_fields')
        digest(prior['approval_sha256']);must(prior['marker'] in (
             {'schema':schema,'approval_sha256':prior['approval_sha256']} for schema in (MODULE_REVISION_SCHEMA,MODULE_SUCCESSOR_SCHEMA)),
             'revision_previous_marker')
        must(type(prior['proof_hashes'])is dict and set(prior['proof_hashes'])==set(revision_proof_names()),'revision_previous_inventory')
        for value in prior['proof_hashes'].values():digest(value)
    return plan


def revision_proof_names():
    return ('approval.json','review.json','journal.json',*(side+'/'+name for side in ('before','after') for name in REVISION_NAMES))


def revision_marker(plan):
    return {'schema':plan['schema'],'approval_sha256':sha(encoded(plan))}


def revision_previous_marker(plan):
    return plan.get('previous_revision',{}).get('marker')


def revision_require_marker(rt,expected):
    path=rt.store/'MODULE_REVISION_ACTIVE.json'
    must(json_read(path,rt.private)==expected if expected is not None else not path.exists(),'revision_active_preimage')


def revision_chain(rt,plan,folder,seen=None, history=None):
    """Archived proofs remain immutable. Only the newest files are live.

    An older committed recovery cannot roll a newer consumer back. Each edge
    proves the actual previous INSTALLED revision and exact archived bytes.
    """
    seen=set() if seen is None else set(seen);ident=sha(encoded(plan))
    must(ident not in seen and len(seen)<32,'revision_chain_cycle_or_limit');seen.add(ident)
    revision_material(rt,plan,folder,history=history)
    if 'previous_revision' not in plan:return
    previous=plan['previous_revision'];pid=previous['approval_sha256'];pf=revision_transaction(rt,pid)
    for name,want in previous['proof_hashes'].items():proof_read(history,pf/name,rt.private,expected=want)
    parent,_=revision_load(rt,pid,recovering=True)
    must(revision_marker(parent)==previous['marker'] and revision_journal(rt,pf,pid)=='INSTALLED', 'revision_parent_not_installed')
    must(parent['core_successor_approval_sha256']==plan['core_successor_approval_sha256'],'revision_parent_core_binding')
    for name in REVISION_NAMES:
        before=proof_read(history,folder/'before'/name,rt.private,expected=plan['files'][name]['before_sha256'])
        after=proof_read(history,pf/'after'/name,rt.private,expected=parent['files'][name]['after_sha256'])
        # A later reviewed Web selection may update unrelated handoff fields.
        must(control_handoff_values(before)==control_handoff_values(after) if name=='handoff' else before==after,
             'revision_parent_preimage:'+name)
    revision_chain(rt,parent,pf,seen,history=history)


def revision_verify_predecessor(rt,plan):
    revision_require_marker(rt,revision_previous_marker(plan))
    if 'previous_revision' in plan:
        pid=plan['previous_revision']['approval_sha256'];parent,pf=revision_load(rt,pid,recovering=True)
        for name,want in plan['previous_revision']['proof_hashes'].items():read(pf/name,rt.private,expected=want)
        must(revision_journal(rt,pf,pid)=='INSTALLED','revision_parent_not_installed')
        applied_module_revision(rt,json_read(rt.preserved()['policy'],rt.private),env_values(read(rt.targets()['handoff'][0],rt.private)))
    else:
        applied_core_successor(rt,json_read(rt.preserved()['policy'],rt.private),env_values(read(rt.targets()['handoff'][0],rt.private)))


def revision_check_files(rt,plan,phase,*,runtime=False, history=None):
    for name,(path,owner,mode) in revision_targets(rt).items():
        if runtime and name=='handoff':
            # Legitimate later Web selection may change unrelated handoff keys.
            actual=control_handoff_values(proof_read(history,path,owner,mode))
            folder=revision_transaction(rt,sha(encoded(plan)))
            wanted=control_handoff_values(proof_read(history,folder/'after/handoff',rt.private,expected=plan['files']['handoff']['after_sha256']))
            must(actual==wanted,'revision_runtime_handoff');continue
        current=sha(proof_read(history,path,owner,mode));entry=plan['files'][name]
        must(current in (set(entry.values()) if phase=='mixed' else {entry[phase+'_sha256']}),'revision_target_drift:'+name)
    for name,path in revision_preserved(rt).items():
        if runtime and name not in {'policy','original-controller-active','overlay-active','role-active','service','token','core-successor-active','lifecycle-adapter'}:continue
        revision_preserved_read(rt,name,path,plan['preserved'][name],history=history)


def revision_material(rt,plan,folder, history=None):
    _,sources=revision_bundles(rt,plan['deploy'],plan['controller_deploy'])
    before={name:proof_read(history,folder/'before'/name,rt.private,expected=plan['files'][name]['before_sha256']) for name in REVISION_NAMES}
    after,updates=revision_render(rt,before,sources,history=history)
    must(updates==plan['handoff_controls'] and all(sha(after[name])==plan['files'][name]['after_sha256'] for name in REVISION_NAMES),
         'revision_render_mismatch')
    for name,raw in after.items():must(proof_read(history,folder/'after'/name,rt.private)==raw,'revision_after_snapshot')
    return before,after


def revision_journal(rt,folder,ident):
    value=json_read(folder/'journal.json',rt.private)
    must(set(value)=={'schema','approval_sha256','phase'} and value['schema'] in {MODULE_REVISION_SCHEMA,MODULE_SUCCESSOR_SCHEMA}
         and value['schema']==json_read(folder/'approval.json',rt.private,ident)['schema']
         and value['approval_sha256']==ident and value['phase'] in PHASES|{'VERIFY_INTENT'},'revision_journal')
    return value['phase']


def prepare_module_revision(rt,request_sha,*,successor=False):
    must(not (rt.store/'CORE_PUBLICATION_ACTIVE.json').exists(),'publication_requires_new_reviewed_transition')
    inputs=rt.store/'module-successor-inputs'/digest(request_sha) if successor else rt.store
    request=json_read(inputs/('request.json' if successor else 'MODULE_REQUEST.json'),rt.private,request_sha)
    must(set(request)=={'schema','deploy','controller_deploy','review_evidence_sha256'}
         and request['schema']==('R25_VMM_MODULE_REVISION_REQUEST_V2' if successor else 'R25_VMM_MODULE_REVISION_REQUEST_V1'),'revision_request')
    _,sources=revision_bundles(rt,request['deploy'],request['controller_deploy'])
    review=read(inputs/('review.json' if successor else 'MODULE_REVIEW.json'),rt.private,expected=request['review_evidence_sha256'])
    must(type(json.loads(review))is dict and bool(json.loads(review)),'revision_review')
    with rt.lease():
        marker=rt.store/'MODULE_REVISION_ACTIVE.json'
        must(marker.exists() if successor else not marker.exists(),'revision_successor_required' if successor else 'revision_already_bound')
        base=revision_base(rt);revision_stopped(rt);revision_apps_committed(rt)
        previous=None
        if successor:
            active=json_read(marker,rt.private);pid=digest(active.get('approval_sha256'));parent,pf=revision_load(rt,pid,recovering=True)
            must(revision_marker(parent)==active and revision_journal(rt,pf,pid)=='INSTALLED','revision_parent_not_installed')
            applied_module_revision(rt,json_read(rt.preserved()['policy'],rt.private),env_values(read(rt.targets()['handoff'][0],rt.private)))
            previous={'approval_sha256':pid,'marker':active,'proof_hashes':{name:sha(read(pf/name,rt.private)) for name in revision_proof_names()}}
        else:
            applied_core_successor(rt,json_read(rt.preserved()['policy'],rt.private),env_values(read(rt.targets()['handoff'][0],rt.private)))
        before={name:read(path,owner,mode) for name,(path,owner,mode) in revision_targets(rt).items()}
        after,updates=revision_render(rt,before,sources)
        must(before['vmm_controller.py']!=after['vmm_controller.py'] and any(before[name]!=after[name] for name in REVISION_NAMES[1:3]),'revision_requires_changed_modules')
        plan={'schema':MODULE_REVISION_SCHEMA,'scope':'V2_ACCEPTANCE_MODULES_ONLY_DISABLED_CLOSED',
              'deploy':request['deploy'],'controller_deploy':request['controller_deploy'],
              'review_evidence_sha256':request['review_evidence_sha256'],'core_successor_approval_sha256':base,
              'private_owner':list(rt.private),'controller_owner':list(rt.scripts),
              'files':{name:{'before_sha256':sha(before[name]),'after_sha256':sha(after[name])} for name in REVISION_NAMES},
              'preserved':{name:sha(revision_preserved_read(rt,name,path)) for name,path in revision_preserved(rt).items()},'handoff_controls':updates}
        if successor:plan.update(schema=MODULE_SUCCESSOR_SCHEMA,scope='SUCCESSOR_MODULES_ONLY_DISABLED_CLOSED',previous_revision=previous)
        revision_validate(rt,plan);folder=rt.store/'module-plans'/digest(request_sha)
        rt.mkdir(folder/'before');rt.mkdir(folder/'after')
        records={'UNSIGNED_PLAN.json':encoded(plan),'review.json':review,
                 **{'before/'+k:v for k,v in before.items()},**{'after/'+k:v for k,v in after.items()}}
        for name,raw in records.items():
            path=folder/name
            if path.exists():must(read(path,rt.private)==raw,'revision_preparation_conflict')
            else:rt.atomic(path,raw)
    return {'outcome':'MODULE_PREPARED_UNSIGNED','plan_sha256':sha(encoded(plan)),'plan_path':str(folder/'UNSIGNED_PLAN.json')}


def revision_input_review(rt,plan):
    if plan['schema']==MODULE_REVISION_SCHEMA:return rt.store/'MODULE_REVIEW.json'
    request={'schema':'R25_VMM_MODULE_REVISION_REQUEST_V2','deploy':plan['deploy'],
             'controller_deploy':plan['controller_deploy'],'review_evidence_sha256':plan['review_evidence_sha256']}
    directory=rt.store/'module-successor-inputs'/sha(encoded(request))
    must(json_read(directory/'request.json',rt.private,sha(encoded(request)))==request,'revision_successor_request')
    return directory/'review.json'


def revision_load(rt,ident,*,recovering=False):
    folder=revision_transaction(rt,ident)
    incoming=rt.store/'module-successor-approvals'/(digest(ident)+'.json')
    plan=revision_validate(rt,json_read(folder/'approval.json' if recovering else incoming if incoming.exists() else rt.store/'MODULE_APPROVAL.json',rt.private,ident))
    must(sha(encoded(plan))==ident,'revision_exact_prepared_plan_bytes')
    review=(folder/'review.json' if recovering else revision_input_review(rt,plan))
    json_read(review,rt.private,plan['review_evidence_sha256'])
    revision_base(rt,plan['core_successor_approval_sha256'])
    revision_bundles(rt,plan['deploy'],plan['controller_deploy'])
    return plan,folder


def preflight_module_revision(rt,ident):
    plan,folder=revision_load(rt,ident)
    with rt.lease():
        revision_stopped(rt);revision_apps_committed(rt);revision_check_files(rt,plan,'before')
        revision_verify_predecessor(rt,plan)
        before={name:read(path,owner,mode) for name,(path,owner,mode) in revision_targets(rt).items()}
        _,sources=revision_bundles(rt,plan['deploy'],plan['controller_deploy']);after,updates=revision_render(rt,before,sources)
        must(updates==plan['handoff_controls'] and all(sha(after[n])==plan['files'][n]['after_sha256'] for n in after),'revision_render_mismatch')
    return {'outcome':'MODULE_PREFLIGHT_PASS','approval_sha256':ident}


def bind_module_revision(rt,ident,*,fault=None):
    plan,folder=revision_load(rt,ident)
    if (folder/'journal.json').exists():
        must(revision_journal(rt,folder,ident)=='INSTALLED','recover_original_module_transaction')
        return recover_module_revision(rt,ident)
    preflight_module_revision(rt,ident)
    safe=False
    try:
        rt.supervise('stop')
        with rt.lease():
            revision_stopped(rt);revision_apps_committed(rt);revision_check_files(rt,plan,'before');rt.require_watchdog_stopped()
            revision_verify_predecessor(rt,plan)
            before={name:read(path,owner,mode) for name,(path,owner,mode) in revision_targets(rt).items()}
            _,sources=revision_bundles(rt,plan['deploy'],plan['controller_deploy']);after,updates=revision_render(rt,before,sources)
            must(updates==plan['handoff_controls'] and all(sha(after[n])==plan['files'][n]['after_sha256'] for n in after),'revision_render_mismatch')
            rt.mkdir(folder/'before');rt.mkdir(folder/'after')
            records={'approval.json':encoded(plan),'review.json':read(revision_input_review(rt,plan),rt.private,expected=plan['review_evidence_sha256']),
                     **{'before/'+k:v for k,v in before.items()},**{'after/'+k:v for k,v in after.items()}}
            for name,raw in records.items():
                path=folder/name
                if path.exists():must(read(path,rt.private)==raw,'revision_snapshot_conflict')
                else:rt.atomic(path,raw)
            rt.write_state(folder/'journal.json',{'schema':plan['schema'],'approval_sha256':ident,'phase':'INSTALL_INTENT'})
            try:
                for name,(path,owner,mode) in revision_targets(rt).items():
                    rt.atomic(path,after[name],before=plan['files'][name]['before_sha256'],owner=owner,mode=mode)
                    if fault:fault(name)
                marker=rt.store/'MODULE_REVISION_ACTIVE.json'
                revision_require_marker(rt,revision_previous_marker(plan))
                rt.atomic(marker,encoded(revision_marker(plan)),before=sha(encoded(revision_previous_marker(plan))) if revision_previous_marker(plan) is not None else None)
                if fault:fault('marker')
                rt.write_state(folder/'journal.json',{'schema':plan['schema'],'approval_sha256':ident,'phase':'VERIFY_INTENT'})
                applied_module_revision(rt,json_read(rt.preserved()['policy'],rt.private),env_values(read(rt.targets()['handoff'][0],rt.private)))
                revision_check_files(rt,plan,'after');revision_stopped(rt)
                if fault:fault('verified')
                rt.write_state(folder/'journal.json',{'schema':plan['schema'],'approval_sha256':ident,'phase':'INSTALLED'})
                safe=True
            except BaseException:
                rt.write_state(folder/'journal.json',{'schema':plan['schema'],'approval_sha256':ident,'phase':'RECOVERY_REQUIRED'});raise
    except BaseException:
        try:revision_check_files(rt,plan,'before');safe=True
        except (Refused,OSError,ValueError,KeyError):pass
        raise
    finally:
        if safe:rt.supervise('start')
    return {'outcome':'MODULE_INSTALLED_DISABLED','approval_sha256':ident}


def applied_module_revision(rt,value,handoff, history=None):
    marker=proof_json(history,rt.store/'MODULE_REVISION_ACTIVE.json',rt.private);ident=digest(marker.get('approval_sha256'))
    plan,folder=revision_load(rt,ident,recovering=True)
    must(marker==revision_marker(plan),'revision_marker')
    must(revision_journal(rt,folder,ident) in {'VERIFY_INTENT','INSTALLED'},'revision_not_installed')
    revision_chain(rt,plan,folder,history=history);revision_check_files(rt,plan,'after',runtime=True,history=history)
    return applied_core_successor(rt,value,handoff,revision=plan,history=history)


def recover_module_revision(rt,ident):
    folder=revision_transaction(rt,ident)
    if not (folder/'journal.json').exists():return {'outcome':'MODULE_NOT_STARTED'}
    plan,folder=revision_load(rt,ident,recovering=True);phase=revision_journal(rt,folder,ident)
    before,_=revision_material(rt,plan,folder)
    if phase=='INSTALLED':
        # Never downgrade a committed consumer after later window consumption.
        revision_require_marker(rt,revision_marker(plan))
        applied_module_revision(rt,json_read(rt.preserved()['policy'],rt.private),env_values(read(rt.targets()['handoff'][0],rt.private)))
        rt.supervise('start');return {'outcome':'MODULE_ALREADY_INSTALLED_SUPERVISION_RESTORED'}
    if phase=='RESTORED':
        revision_check_files(rt,plan,'before')
        revision_verify_predecessor(rt,plan)
        rt.supervise('start');return {'outcome':'MODULE_ALREADY_RESTORED'}
    # Binding already paused supervision. On partial state do not invoke a
    # potentially inconsistent stop wrapper; prove watchdog stopped under lease.
    with rt.lease():
        revision_stopped(rt);revision_apps_committed(rt);rt.require_watchdog_stopped();revision_check_files(rt,plan,'mixed')
        marker=rt.store/'MODULE_REVISION_ACTIVE.json'
        previous=revision_previous_marker(plan)
        actual=json_read(marker,rt.private) if marker.exists() else None
        must(actual in (previous,revision_marker(plan)),'revision_foreign_marker')
        if 'previous_revision' in plan:
            pf=revision_transaction(rt,plan['previous_revision']['approval_sha256'])
            for name,want in plan['previous_revision']['proof_hashes'].items():read(pf/name,rt.private,expected=want)
        rt.write_state(folder/'journal.json',{'schema':plan['schema'],'approval_sha256':ident,'phase':'RESTORE_INTENT'})
        for name,(path,owner,mode) in reversed(list(revision_targets(rt).items())):
            current=sha(read(path,owner,mode))
            if current!=plan['files'][name]['before_sha256']:
                rt.atomic(path,before[name],before=plan['files'][name]['after_sha256'],owner=owner,mode=mode)
        if actual==revision_marker(plan):
            if previous is not None:rt.atomic(marker,encoded(previous),before=sha(encoded(actual)))
            else:
                marker.unlink();fd=os.open(marker.parent,os.O_DIRECTORY|os.O_NOFOLLOW)
                try:os.fsync(fd)
                finally:os.close(fd)
        revision_check_files(rt,plan,'before')
        revision_verify_predecessor(rt,plan)
        rt.write_state(folder/'journal.json',{'schema':plan['schema'],'approval_sha256':ident,'phase':'RESTORED'})
    rt.supervise('start');return {'outcome':'MODULE_RESTORED','approval_sha256':ident}


# One finite transition from the installed Core successor + V2 module chain.
# No CLI/root override, no alternate ledger, and no rewrite of parent proofs.
CORE_PUBLICATION_SCHEMA = 'R25_MANAGED_VMM_CORE_PUBLICATION_BINDING_V1'
CORE_PUBLICATION_ACTIVE_SCHEMA = 'R25_VMM_CORE_PUBLICATION_ACTIVE_V1'
PUBLICATION_FILES = ('assistant_release.py','assistant_runtime.py','assistant_runtime_overlay.py',
    'assistant_acceptance.py','assistant_backup.py','upgrade_assistant_controller.py','core_business.py',
    'core_runtime.py','core_release_guard.py','core_publish.py','publisher_transaction.py','r25_storage.py',
    'ai_publish.py','ai_release_candidate.py','ai_release_guard.py','ai_runtime.py','core_acceptance.py',
    'vmm_controller.py','vmm_lifecycle.py','vmm_service.py')


def proof_read(history,path,owner=(0,0),mode=0o600,expected=None):
    """Read a retained preimage only inside a separately verified new proof.

    The map is built from fixed targets, never from paths in an approval. Live
    after-images are checked separately. Archived files always use private 0600
    metadata, even when the original operational script was 0700.
    """
    if history is not None and Path(path) in history:
        saved,private,want=history[Path(path)]
        raw=read(saved,private,expected=want)
        must(expected is None or sha(raw)==digest(expected),'publication_preimage_digest')
        return raw
    return read(path,owner,mode,expected)


def proof_json(history,path,owner=(0,0),expected=None):
    # Use the same strict duplicate-key contract as json_read.
    def pairs(items):
        result={}
        for key,value in items:
            must(key not in result,'json_duplicate_key');result[key]=value
        return result
    return json.loads(proof_read(history,path,owner,expected=expected),object_pairs_hook=pairs)


def publication_targets(rt):
    p=rt.root/'operations/r25-publisher'
    paths={n:(p/n,rt.private,0o600) for n in PUBLICATION_FILES}
    paths.update(policy=(rt.root/'runtime/core-publications/POLICY.json',rt.private,0o600),
        handoff=rt.targets()['handoff'],guard=rt.targets()['operation-guard'],role=rt.targets()['role'],
        lifecycle=rt.targets()['lifecycle'],
        **{'critic-wrapper':(rt.root/'operations/r25-private-critic-env-policy-v2.py',rt.scripts,0o700),
           'ai-policy':(rt.root/'runtime/ai-publications/POLICY.json',rt.private,0o600),
           'ai-guard':(rt.root/'operations/ai_release_guard.py',rt.scripts,0o700)})
    return paths


def publication_preserved(rt):
    return {k:p for k,p in revision_preserved(rt).items() if k not in {'policy','original-controller-active'}} | {
        'module-active':rt.store/'MODULE_REVISION_ACTIVE.json'}


def capture_core_publication(rt,deploy):
    must(not (rt.store/'CORE_PUBLICATION_ACTIVE.json').exists() and not (rt.store/'CORE_PUBLICATION_ACTIVE.json').is_symlink(),'publication_already_bound')
    revision_stopped(rt);revision_apps_committed(rt)
    policy=json_read(rt.preserved()['policy'],rt.private)
    must(policy.get('upgrade',{}).get('core_followup',{}).get('schema')=='R25_MANAGED_VMM_CORE_SUCCESSOR_V1',
         'publication_requires_core_successor')
    marker=json_read(rt.store/'MODULE_REVISION_ACTIVE.json',rt.private)
    must(marker.get('schema')==MODULE_SUCCESSOR_SCHEMA,'publication_requires_module_v2')
    ident=digest(marker.get('approval_sha256'));parent,folder=revision_load(rt,ident,recovering=True)
    must(revision_journal(rt,folder,ident)=='INSTALLED','publication_parent_incomplete')
    applied_module_revision(rt,policy,env_values(read(rt.targets()['handoff'][0],rt.private)))
    cid=revision_base(rt);core=rt.root/'runtime/core-publications/controller-upgrades'/cid
    return {'deploy':deploy,'previous_revision':{'marker':marker,
            'proof_hashes':{n:sha(read(folder/n,rt.private)) for n in revision_proof_names()}},
        'core_successor_approval_sha256':cid,'core_successor_journal_sha256':sha(read(core/'journal.json',rt.private)),
        'control_active_sha256':sha(read(rt.preserved()['original-controller-active'],rt.private)),
        'preserved':{n:sha(revision_preserved_read(rt,n,p)) for n,p in publication_preserved(rt).items()}}


def publication_history(rt,plan,phase):
    folder=rt.root/'runtime/core-publications/controller-upgrades'/sha(encoded(plan))
    entries={**plan['files'],**plan['operational']};history={}
    for name,(path,owner,mode) in publication_targets(rt).items():
        saved=folder/'before'/name
        if saved.exists():
            read(saved,rt.private,expected=entries[name]['before_sha256'])
            history[path]=(saved,rt.private,entries[name]['before_sha256'])
        else:
            must(phase=='before','publication_missing_before_snapshot')
            read(path,owner,mode,entries[name]['before_sha256'])
    active=rt.preserved()['original-controller-active'];saved=folder/'before/CONTROL_UPGRADE_ACTIVE.json'
    if saved.exists():history[active]=(saved,rt.private,plan['vmm']['control_active_sha256'])
    else:
        must(phase=='before','publication_missing_active_snapshot')
        read(active,rt.private,expected=plan['vmm']['control_active_sha256'])
    return history


def verify_core_publication(rt,plan,phase='before',*,runtime=False,historical=None):
    must(plan.get('schema')==CORE_PUBLICATION_SCHEMA and phase in {'before','mixed','after'},'publication_schema')
    must(plan['private_owner']==list(rt.private) and plan['controller_owner']==list(rt.scripts),'publication_owner')
    entries={**plan['files'],**plan['operational']}
    must(set(plan['files'])==set(PUBLICATION_FILES) and set(entries)==set(publication_targets(rt)), 'publication_inventory')
    binding=plan['vmm']
    must(set(binding)=={'deploy','previous_revision','core_successor_approval_sha256','core_successor_journal_sha256',
         'control_active_sha256','preserved'} and set(binding['preserved'])==set(publication_preserved(rt)), 'publication_binding_fields')
    previous=binding['previous_revision']
    must(set(previous)=={'marker','proof_hashes'} and set(previous['proof_hashes'])==set(revision_proof_names()),'publication_parent_fields')
    marker=previous['marker'];ident=digest(marker.get('approval_sha256'))
    must(marker=={'schema':MODULE_SUCCESSOR_SCHEMA,'approval_sha256':ident},'publication_requires_module_v2')
    revision_require_marker(rt,marker)
    parent,pf=revision_load(rt,ident,recovering=True)
    must(revision_journal(rt,pf,ident)=='INSTALLED','publication_parent_incomplete')
    for name,want in previous['proof_hashes'].items():read(pf/name,rt.private,expected=want)
    cid=revision_base(rt,binding['core_successor_approval_sha256'])
    must(parent['core_successor_approval_sha256']==cid,'publication_parent_core')
    core=rt.root/'runtime/core-publications/controller-upgrades'/cid
    read(core/'journal.json',rt.private,expected=binding['core_successor_journal_sha256'])
    _,sources=revision_bundles(rt,binding['deploy'],plan['deploy'])
    must(all(entries[n]['after_sha256']==sha(sources[n]) for n in MODULES),'publication_module_sources')
    for name in PUBLICATION_FILES:
        if name not in MODULES:
            read(rt.root/'operations/r25-controller-candidates'/plan['deploy']['commit']/name,rt.private,expected=entries[name]['after_sha256'])
    for name in ('critic-wrapper','lifecycle','ai-policy','ai-guard'):
        must(entries[name]['before_sha256']==entries[name]['after_sha256'],'publication_unrelated_control')
    must(entries['guard']['after_sha256']==entries['core_release_guard.py']['after_sha256'],'publication_same_guard')
    # Lifecycle and all policy settings stay unchanged; only the managed service
    # protocol, controller proof loader and approved Core control binding change.
    must(entries['vmm_lifecycle.py']['before_sha256']==entries['vmm_lifecycle.py']['after_sha256'],'publication_lifecycle_unchanged')
    history=publication_history(rt,plan,phase)
    oldpolicy=proof_json(history,rt.preserved()['policy'],rt.private,entries['policy']['before_sha256'])
    oldhand=proof_read(history,rt.targets()['handoff'][0],rt.private,expected=entries['handoff']['before_sha256'])
    must(oldpolicy.get('upgrade',{}).get('core_followup',{}).get('schema')=='R25_MANAGED_VMM_CORE_SUCCESSOR_V1','publication_requires_core_successor')
    # Existing complete consumer proof path, against the immutable exact preimage.
    applied_module_revision(rt,oldpolicy,env_values(oldhand),history=history)
    oldrole=proof_json(history,rt.targets()['role'][0],rt.private,entries['role']['before_sha256'])
    role=dict(oldrole,service_script_sha256=entries['vmm_service.py']['after_sha256'])
    must(sha(encoded(role))==entries['role']['after_sha256'] and role['enabled'] is False,'publication_role_render')
    updates={'R25_CORE_RELEASE_POLICY_SHA256':entries['policy']['after_sha256'],
        'R25_CORE_RELEASE_GUARD_SHA256':entries['guard']['after_sha256'],
        'R25_VMM_CONTROLLER_SHA256':entries['vmm_controller.py']['after_sha256'],
        'R25_VMM_LIFECYCLE_SHA256':entries['vmm_lifecycle.py']['after_sha256'],
        'R25_VMM_SERVICE_SHA256':entries['vmm_service.py']['after_sha256'],'R25_VMM_ROLE_SHA256':entries['role']['after_sha256']}
    afterhand=oldhand;values=env_values(oldhand)
    for key,want in updates.items():
        line=(key+'='+values[key]+'\n').encode();must(afterhand.count(line)==1,'publication_handoff_line')
        afterhand=afterhand.replace(line,(key+'='+want+'\n').encode())
    must(sha(afterhand)==entries['handoff']['after_sha256'],'publication_handoff_render')
    for name,(path,owner,mode) in publication_targets(rt).items():
        raw=proof_read(historical,path,owner,mode);entry=entries[name]
        if runtime and name=='handoff':
            current=env_values(raw);wanted=env_values(afterhand)
            keys=set(control_handoff_values(afterhand))|{'R25_CORE_RELEASE_POLICY_SHA256'}
            must(all(current.get(k)==wanted[k] for k in keys),'publication_runtime_handoff')
        else:must(sha(raw) in (set(entry.values()) if phase=='mixed' else {entry[phase+'_sha256']}),'publication_target_drift:'+name)
    for name,path in publication_preserved(rt).items():
        if runtime and name not in {'overlay-active','role-active','service','token','core-successor-active','lifecycle-adapter','module-active'}:continue
        revision_preserved_read(rt,name,path,binding['preserved'][name],history=historical)
    current=proof_read(historical,rt.preserved()['original-controller-active'],rt.private)
    newactive=encoded({'schema':'R25_CORE_CONTROLLER_UPGRADE_ACTIVE_V1','approval_sha256':sha(encoded(plan))})
    must(sha(current) in ({binding['control_active_sha256']} if phase=='before' else {sha(newactive)} if phase=='after' else {binding['control_active_sha256'],sha(newactive)}),'publication_controller_pointer')
    if not runtime:revision_stopped(rt)
    return oldpolicy


def applied_core_publication(rt,value,handoff):
    marker=json_read(rt.store/'CORE_PUBLICATION_ACTIVE.json',rt.private);ident=digest(marker.get('approval_sha256'))
    must(marker=={'schema':CORE_PUBLICATION_ACTIVE_SCHEMA,'approval_sha256':ident},'publication_marker')
    read(rt.store/'CORE_PUBLICATION_ACTIVE.json',rt.private,expected=sha(encoded(marker)))
    folder=rt.root/'runtime/core-publications/controller-upgrades'/ident
    plan=json_read(folder/'approval.json',rt.private,ident);record=json_read(folder/'journal.json',rt.private)
    json_read(folder/'review.json',rt.private,plan['review_evidence_sha256'])
    must(record.get('schema')==CORE_PUBLICATION_SCHEMA and record.get('approval_sha256')==ident and
         record.get('phase') in {'VERIFY_INTENT','INSTALLED'},'publication_incomplete')
    old=verify_core_publication(rt,plan,'after',runtime=True)
    must(json_read(rt.preserved()['policy'],rt.private,plan['operational']['policy']['after_sha256'])==value and
         env_values(read(rt.targets()['handoff'][0],rt.private))==handoff,'publication_arguments')
    must(value['upgrade']['core_followup']['schema']=='R25_MANAGED_VMM_CORE_PUBLICATION_V1' and
         value['upgrade']['core_followup']['predecessor_policy_sha256']==plan['operational']['policy']['before_sha256'],
         'publication_policy_binding')
    result=copy.deepcopy(value)
    result['controllers']['lifecycle_adapter.py']=sha(read(rt.targets()['lifecycle'][0],rt.scripts,0o700))
    return result


# Finite successor of the installed V1 publication; no repeat/general chain.
PUBLICATION_SUCCESSOR_SCHEMA = 'R25_MANAGED_VMM_CORE_PUBLICATION_SUCCESSOR_BINDING_V1'
PUBLICATION_SUCCESSOR_MARKER = 'R25_VMM_CORE_PUBLICATION_SUCCESSOR_ACTIVE_V1'
PUBLICATION_SUCCESSOR_MUTABLE = frozenset(('core_business.py','core_release_guard.py',
    'core_runtime.py','upgrade_assistant_controller.py','vmm_controller.py',
    'guard','policy','handoff','lifecycle'))


def publication_proof_names(rt):
    return {'approval.json','review.json','journal.json','before/CONTROL_UPGRADE_ACTIVE.json'} | {
        'before/'+name for name in publication_targets(rt)}


def publication_successor_preserved(rt):
    return {k:p for k,p in publication_preserved(rt).items() if k!='lifecycle-adapter'} | {
        'publication-active':rt.store/'CORE_PUBLICATION_ACTIVE.json'}


def capture_publication_successor(rt,deploy):
    must(not (rt.store/'CORE_PUBLICATION_SUCCESSOR_ACTIVE.json').exists() and
         not (rt.store/'CORE_PUBLICATION_SUCCESSOR_ACTIVE.json').is_symlink(),'publication_successor_already_bound')
    must(rt.fd is not None, 'lease_required')
    held,live=os.fstat(rt.fd),rt.lock.stat()
    must((held.st_dev,held.st_ino)==(live.st_dev,live.st_ino),'lease_inode')
    revision_stopped(rt);revision_apps_committed(rt)
    value=json_read(rt.preserved()['policy'],rt.private)
    must(value['upgrade']['core_followup']['schema']=='R25_MANAGED_VMM_CORE_PUBLICATION_V1',
         'publication_successor_requires_v1')
    marker=json_read(rt.store/'CORE_PUBLICATION_ACTIVE.json',rt.private)
    ident=digest(marker.get('approval_sha256'))
    must(marker=={'schema':CORE_PUBLICATION_ACTIVE_SCHEMA,'approval_sha256':ident},'publication_successor_parent_marker')
    folder=rt.root/'runtime/core-publications/controller-upgrades'/ident
    plan=json_read(folder/'approval.json',rt.private,ident)
    record=json_read(folder/'journal.json',rt.private)
    must(plan['schema']==CORE_PUBLICATION_SCHEMA and record.get('phase')=='INSTALLED',
         'publication_successor_parent_incomplete')
    applied_core_publication(rt,value,env_values(read(rt.targets()['handoff'][0],rt.private)))
    names=publication_proof_names(rt)
    must({p.relative_to(folder).as_posix() for p in folder.rglob('*') if not p.is_dir()}==names,
         'publication_successor_parent_inventory')
    return {'deploy':deploy,'previous_publication':{'marker':marker,
        'proof_hashes':{n:sha(read(folder/n,rt.private)) for n in sorted(names)}},
        'control_active_sha256':sha(read(rt.preserved()['original-controller-active'],rt.private)),
        'preserved':{n:sha(revision_preserved_read(rt,n,p)) for n,p in publication_successor_preserved(rt).items()}}


def verify_publication_successor(rt,plan,phase='before',*,runtime=False,historical=None):
    must(plan.get('schema')==PUBLICATION_SUCCESSOR_SCHEMA and phase in {'before','mixed','after'},'publication_successor_schema')
    must(plan['private_owner']==list(rt.private) and plan['controller_owner']==list(rt.scripts),'publication_successor_owner')
    entries={**plan['files'],**plan['operational']}
    must(set(plan['files'])==set(PUBLICATION_FILES) and set(entries)==set(publication_targets(rt)),
         'publication_successor_inventory')
    binding=plan['vmm']
    must(set(binding)=={'deploy','previous_publication','control_active_sha256','preserved'} and
         set(binding['preserved'])==set(publication_successor_preserved(rt)),'publication_successor_fields')
    previous=binding['previous_publication'];marker=previous['marker'];ident=digest(marker.get('approval_sha256'))
    must(set(previous)=={'marker','proof_hashes'} and set(previous['proof_hashes'])==publication_proof_names(rt) and
         marker=={'schema':CORE_PUBLICATION_ACTIVE_SCHEMA,'approval_sha256':ident},'publication_successor_parent_fields')
    must(json_read(rt.store/'CORE_PUBLICATION_ACTIVE.json',rt.private)==marker,'publication_successor_parent_pointer')
    folder=rt.root/'runtime/core-publications/controller-upgrades'/ident
    for name,want in previous['proof_hashes'].items():read(folder/name,rt.private,expected=want)
    parent=json_read(folder/'approval.json',rt.private,ident)
    record=json_read(folder/'journal.json',rt.private)
    must(parent['schema']==CORE_PUBLICATION_SCHEMA and record.get('schema')==CORE_PUBLICATION_SCHEMA and
         record.get('approval_sha256')==ident and record.get('phase')=='INSTALLED','publication_successor_parent_incomplete')
    must(plan['installed_control']=={'approval_sha256':ident,'journal_sha256':previous['proof_hashes']['journal.json']},
         'publication_successor_control_parent')
    history=publication_history(rt,plan,phase)
    # Verify the entire original V1 proof against the bound retained before-images.
    # No old proof, marker, consumption or accepted application record is edited.
    verify_core_publication(rt,parent,'after',runtime=True,historical=history)
    old=proof_json(history,rt.preserved()['policy'],rt.private,entries['policy']['before_sha256'])
    must(entries['policy']['before_sha256']==parent['operational']['policy']['after_sha256'] and
         old['upgrade']['core_followup']['schema']=='R25_MANAGED_VMM_CORE_PUBLICATION_V1',
         'publication_successor_policy_parent')
    _,sources=revision_bundles(rt,binding['deploy'],plan['deploy'])
    for name in PUBLICATION_FILES:
        if name in MODULES:must(entries[name]['after_sha256']==sha(sources[name]),'publication_successor_module_sources')
        else:read(rt.root/'operations/r25-controller-candidates'/plan['deploy']['commit']/name,
                  rt.private,expected=entries[name]['after_sha256'])
    for name,entry in entries.items():
        if name not in PUBLICATION_SUCCESSOR_MUTABLE:
            must(entry['before_sha256']==entry['after_sha256'],'publication_successor_unrelated_change:'+name)
    must(entries['guard']['after_sha256']==entries['core_release_guard.py']['after_sha256'],'publication_successor_same_guard')
    # The exact old lifecycle admits only the existing-watchdog Community hook.
    renderer_path=rt.root/'operations/r25-controller-candidates'/plan['deploy']['commit']/'control_overlay.py'
    renderer_raw=read(renderer_path,rt.private)
    module=importlib.util.module_from_spec(importlib.util.spec_from_file_location('_community_lifecycle_renderer',renderer_path))
    import sys
    sys.modules[module.__name__]=module
    exec(compile(renderer_raw,str(renderer_path),'exec',dont_inherit=True),module.__dict__)
    before=proof_read(history,rt.targets()['lifecycle'][0],rt.scripts,0o700,entries['lifecycle']['before_sha256'])
    must(sha(module.render_community_lifecycle(before))==entries['lifecycle']['after_sha256'],'publication_successor_lifecycle_render')
    oldhand=proof_read(history,rt.targets()['handoff'][0],rt.private,expected=entries['handoff']['before_sha256'])
    updates={'R25_CORE_RELEASE_POLICY_SHA256':entries['policy']['after_sha256'],
        'R25_CORE_RELEASE_GUARD_SHA256':entries['guard']['after_sha256'],
        'R25_VMM_CONTROLLER_SHA256':entries['vmm_controller.py']['after_sha256'],
        'R25_LIFECYCLE_ADAPTER_SHA256':entries['lifecycle']['after_sha256']}
    afterhand=oldhand;values=env_values(oldhand)
    for key,want in updates.items():
        line=(key+'='+values[key]+'\n').encode();must(afterhand.count(line)==1,'publication_successor_handoff_line')
        afterhand=afterhand.replace(line,(key+'='+want+'\n').encode())
    must(sha(afterhand)==entries['handoff']['after_sha256'],'publication_successor_handoff_render')
    for name,(path,owner,mode) in publication_targets(rt).items():
        raw=proof_read(historical,path,owner,mode);entry=entries[name]
        if runtime and name=='handoff':
            actual,wanted=env_values(raw),env_values(afterhand)
            keys=set(control_handoff_values(afterhand))|{'R25_CORE_RELEASE_POLICY_SHA256'}
            must(all(actual.get(k)==wanted[k] for k in keys),'publication_successor_runtime_handoff')
        else:must(sha(raw) in (set(entry.values()) if phase=='mixed' else {entry[phase+'_sha256']}),
                  'publication_successor_target_drift:'+name)
    for name,path in publication_successor_preserved(rt).items():
        if runtime and name not in {'overlay-active','role-active','service','token','core-successor-active','module-active','publication-active'}:continue
        revision_preserved_read(rt,name,path,binding['preserved'][name])
    current=proof_read(historical,rt.preserved()['original-controller-active'],rt.private)
    new=encoded({'schema':'R25_CORE_CONTROLLER_UPGRADE_ACTIVE_V1','approval_sha256':sha(encoded(plan))})
    allowed={binding['control_active_sha256']} if phase=='before' else {sha(new)} if phase=='after' else {binding['control_active_sha256'],sha(new)}
    must(sha(current) in allowed,'publication_successor_controller_pointer')
    if not runtime:revision_stopped(rt)
    return old


def applied_publication_successor(rt,value,handoff):
    marker=json_read(rt.store/'CORE_PUBLICATION_SUCCESSOR_ACTIVE.json',rt.private)
    ident=digest(marker.get('approval_sha256'))
    must(marker=={'schema':PUBLICATION_SUCCESSOR_MARKER,'approval_sha256':ident},'publication_successor_marker')
    folder=rt.root/'runtime/core-publications/controller-upgrades'/ident
    plan=json_read(folder/'approval.json',rt.private,ident);record=json_read(folder/'journal.json',rt.private)
    json_read(folder/'review.json',rt.private,plan['review_evidence_sha256'])
    must(record.get('schema')==PUBLICATION_SUCCESSOR_SCHEMA and record.get('approval_sha256')==ident and
         record.get('phase') in {'VERIFY_INTENT','INSTALLED'},'publication_successor_incomplete')
    verify_publication_successor(rt,plan,'after',runtime=True)
    must(json_read(rt.preserved()['policy'],rt.private,plan['operational']['policy']['after_sha256'])==value and
         env_values(read(rt.targets()['handoff'][0],rt.private))==handoff,'publication_successor_arguments')
    must(value['upgrade']['core_followup']['schema']=='R25_MANAGED_VMM_CORE_PUBLICATION_SUCCESSOR_V1' and
         value['upgrade']['core_followup']['predecessor_policy_sha256']==plan['operational']['policy']['before_sha256'],
         'publication_successor_policy_binding')
    result=copy.deepcopy(value)
    result['controllers']['lifecycle_adapter.py']=plan['operational']['lifecycle']['after_sha256']
    return result


# One repair of the installed Community successor whose Core publish RESTORED.
# No repeat, arbitrary predecessor, or mutation of the failed candidate proof.
PUBLICATION_REPAIR_SCHEMA = 'R25_MANAGED_VMM_CORE_PUBLICATION_REPAIR_BINDING_V1'
PUBLICATION_REPAIR_MARKER = 'R25_VMM_CORE_PUBLICATION_REPAIR_ACTIVE_V1'
PUBLICATION_REPAIR_MUTABLE = PUBLICATION_SUCCESSOR_MUTABLE - {'core_runtime.py','lifecycle'}
RESTORED_CORE_PROOFS = frozenset(('journal.json','snapshot.json','assistant-journal.json',
    'assistant-recovery.json','assistant-backup/manifest.json','http-acceptance.json'))


def publication_repair_preserved(rt):
    return publication_successor_preserved(rt) | {
        'publication-successor-active':rt.store/'CORE_PUBLICATION_SUCCESSOR_ACTIVE.json'}


def restored_core_evidence(rt,old,bound=None,*,runtime=False):
    """Fixed retained transaction proofs, never a snapshot restore instruction."""
    store=rt.root/'runtime/core-publications'
    active=json_read(store/'ACTIVE.json',rt.private)
    tx=digest(bound['transaction_id'] if bound is not None else active.get('transaction_id'),32)
    folder=store/'transactions'/tx
    hashes={n:sha(read(folder/n,rt.private)) for n in sorted(RESTORED_CORE_PROOFS)}
    if bound is not None:
        must(set(bound)=={'transaction_id','proof_hashes','active_sha256','current_sha256'} and
             hashes==bound['proof_hashes'],'publication_repair_restored_proof_drift')
    journal=json_read(folder/'journal.json',rt.private)
    snapshot=json_read(folder/'snapshot.json',rt.private,journal['snapshot_sha256'])
    baseline=old['upgrade']['baseline_release'];candidate=old['upgrade']['candidate']
    must(journal.get('schema')=='R25_CORE_TRANSACTION_V1' and journal.get('phase')=='RESTORED' and
         journal.get('transaction_id')==journal.get('snapshot_id')==tx and
         journal.get('current')==baseline and
         all(journal['candidate'].get(k)==candidate[k] for k in ('commit_sha','artifact_sha256')),
         'publication_repair_requires_restored_candidate')
    must(snapshot.get('schema')=='R25_CORE_SNAPSHOT_V1' and snapshot.get('transaction_id')==tx and
         snapshot.get('current')==baseline and snapshot.get('candidate')==journal['candidate'] and
         snapshot.get('before_current',{}).get('release')==baseline,'publication_repair_snapshot_identity')
    accepted=store/'releases'/(candidate['artifact_sha256']+'-'+candidate['commit_sha'])/'record.json'
    record=json_read(accepted,rt.private,journal['candidate']['accepted_record_sha256'])
    must(record.get('policy_sha256')==sha(encoded(old)) and
         all(record.get(k)==candidate[k] for k in candidate),'publication_repair_failed_candidate_binding')
    recovery=json_read(folder/'assistant-recovery.json',rt.private)
    must(recovery.get('outcome')=='FORWARD_SCHEMA_PRESERVED' and
         recovery.get('database_restore') is False and recovery.get('automatic_replay') is False,
         'publication_repair_forward_data_required')
    schema=json_read(folder/'assistant-journal.json',rt.private)
    must(schema.get('schema')=='R25_ASSISTANT_SCHEMA_TRANSACTION_V1' and schema.get('phase')=='SCHEMA_READY' and
         any(row.get('phase')=='BACKUP_VERIFIED' and row.get('manifest_sha256')==hashes['assistant-backup/manifest.json']
             for row in schema.get('history',[])),'publication_repair_backup_proof')
    if not runtime:
        current=json_read(store/'CURRENT.json',rt.private)
        must(active=={'schema':'R25_CORE_ACTIVE_V1','transaction_id':tx} and
             current==snapshot['before_current'],'publication_repair_restored_current')
        revision_apps_committed(rt)
        if bound is not None:
            read(store/'ACTIVE.json',rt.private,expected=bound['active_sha256'])
            read(store/'CURRENT.json',rt.private,expected=bound['current_sha256'])
    return {'transaction_id':tx,'proof_hashes':hashes,
        'active_sha256':sha(read(store/'ACTIVE.json',rt.private)),
        'current_sha256':sha(read(store/'CURRENT.json',rt.private))}


def capture_publication_repair(rt,deploy):
    marker_path=rt.store/'CORE_PUBLICATION_REPAIR_ACTIVE.json'
    must(not marker_path.exists() and not marker_path.is_symlink(),'publication_repair_already_bound')
    must(rt.fd is not None,'lease_required')
    held,live=os.fstat(rt.fd),rt.lock.stat()
    must((held.st_dev,held.st_ino)==(live.st_dev,live.st_ino),'lease_inode')
    revision_stopped(rt);revision_apps_committed(rt)
    old=json_read(rt.preserved()['policy'],rt.private)
    must(old['upgrade']['core_followup']['schema']=='R25_MANAGED_VMM_CORE_PUBLICATION_SUCCESSOR_V1',
         'publication_repair_requires_successor')
    applied_publication_successor(rt,old,env_values(read(rt.targets()['handoff'][0],rt.private)))
    marker=json_read(rt.store/'CORE_PUBLICATION_SUCCESSOR_ACTIVE.json',rt.private)
    ident=digest(marker.get('approval_sha256'));folder=rt.root/'runtime/core-publications/controller-upgrades'/ident
    must(json_read(folder/'journal.json',rt.private).get('phase')=='INSTALLED','publication_repair_parent_incomplete')
    names=publication_proof_names(rt)
    must({p.relative_to(folder).as_posix() for p in folder.rglob('*') if not p.is_dir()}==names,
         'publication_repair_parent_inventory')
    return {'deploy':deploy,'previous_successor':{'marker':marker,
        'proof_hashes':{n:sha(read(folder/n,rt.private)) for n in sorted(names)}},
        'restored_core':restored_core_evidence(rt,old),
        'control_active_sha256':sha(read(rt.preserved()['original-controller-active'],rt.private)),
        'preserved':{n:sha(revision_preserved_read(rt,n,p)) for n,p in publication_repair_preserved(rt).items()}}


def verify_publication_repair(rt,plan,phase='before',*,runtime=False,historical=None):
    must(plan.get('schema')==PUBLICATION_REPAIR_SCHEMA and phase in {'before','mixed','after'},'publication_repair_schema')
    must(plan['private_owner']==list(rt.private) and plan['controller_owner']==list(rt.scripts),'publication_repair_owner')
    entries={**plan['files'],**plan['operational']};binding=plan['vmm']
    must(set(plan['files'])==set(PUBLICATION_FILES) and set(entries)==set(publication_targets(rt)),'publication_repair_inventory')
    must(set(binding)=={'deploy','previous_successor','restored_core','control_active_sha256','preserved'} and
         set(binding['preserved'])==set(publication_repair_preserved(rt)),'publication_repair_fields')
    previous=binding['previous_successor'];marker=previous['marker'];ident=digest(marker.get('approval_sha256'))
    must(set(previous)=={'marker','proof_hashes'} and set(previous['proof_hashes'])==publication_proof_names(rt) and
         marker=={'schema':PUBLICATION_SUCCESSOR_MARKER,'approval_sha256':ident},'publication_repair_parent_fields')
    must(json_read(rt.store/'CORE_PUBLICATION_SUCCESSOR_ACTIVE.json',rt.private)==marker,'publication_repair_parent_pointer')
    folder=rt.root/'runtime/core-publications/controller-upgrades'/ident
    for name,want in previous['proof_hashes'].items():read(folder/name,rt.private,expected=want)
    parent=json_read(folder/'approval.json',rt.private,ident);record=json_read(folder/'journal.json',rt.private)
    must(parent['schema']==PUBLICATION_SUCCESSOR_SCHEMA and record.get('schema')==PUBLICATION_SUCCESSOR_SCHEMA and
         record.get('approval_sha256')==ident and record.get('phase')=='INSTALLED','publication_repair_parent_incomplete')
    must(plan['installed_control']=={'approval_sha256':ident,'journal_sha256':previous['proof_hashes']['journal.json']},
         'publication_repair_control_parent')
    history=publication_history(rt,plan,phase)
    verify_publication_successor(rt,parent,'after',runtime=True,historical=history)
    old=proof_json(history,rt.preserved()['policy'],rt.private,entries['policy']['before_sha256'])
    must(entries['policy']['before_sha256']==parent['operational']['policy']['after_sha256'] and
         old['upgrade']['core_followup']['schema']=='R25_MANAGED_VMM_CORE_PUBLICATION_SUCCESSOR_V1' and
         plan['current_release']==old['upgrade']['baseline_release'],'publication_repair_baseline')
    restored_core_evidence(rt,old,binding['restored_core'],runtime=runtime)
    _,sources=revision_bundles(rt,binding['deploy'],plan['deploy'])
    for name in PUBLICATION_FILES:
        if name in MODULES:must(entries[name]['after_sha256']==sha(sources[name]),'publication_repair_module_sources')
        else:read(rt.root/'operations/r25-controller-candidates'/plan['deploy']['commit']/name,rt.private,expected=entries[name]['after_sha256'])
    for name,entry in entries.items():
        if name not in PUBLICATION_REPAIR_MUTABLE:
            must(entry['before_sha256']==entry['after_sha256'],'publication_repair_unrelated_change:'+name)
    must(entries['guard']['after_sha256']==entries['core_release_guard.py']['after_sha256'],'publication_repair_same_guard')
    afterhand=proof_read(history,rt.targets()['handoff'][0],rt.private,expected=entries['handoff']['before_sha256'])
    values=env_values(afterhand)
    for key,name in (('R25_CORE_RELEASE_POLICY_SHA256','policy'),('R25_CORE_RELEASE_GUARD_SHA256','guard'),('R25_VMM_CONTROLLER_SHA256','vmm_controller.py')):
        line=(key+'='+values[key]+'\n').encode();must(afterhand.count(line)==1,'publication_repair_handoff_line')
        afterhand=afterhand.replace(line,(key+'='+entries[name]['after_sha256']+'\n').encode())
    must(sha(afterhand)==entries['handoff']['after_sha256'],'publication_repair_handoff_render')
    for name,(path,owner,mode) in publication_targets(rt).items():
        raw=proof_read(historical,path,owner,mode);entry=entries[name]
        if runtime and name=='handoff':
            actual,wanted=env_values(raw),env_values(afterhand)
            must(all(actual.get(k)==wanted[k] for k in set(control_handoff_values(afterhand))|{'R25_CORE_RELEASE_POLICY_SHA256'}),'publication_repair_runtime_handoff')
        else:must(sha(raw) in (set(entry.values()) if phase=='mixed' else {entry[phase+'_sha256']}),'publication_repair_target_drift:'+name)
    for name,path in publication_repair_preserved(rt).items():
        if runtime and name not in {'overlay-active','role-active','service','token','core-successor-active','module-active','publication-active','publication-successor-active'}:continue
        revision_preserved_read(rt,name,path,binding['preserved'][name])
    current=proof_read(historical,rt.preserved()['original-controller-active'],rt.private)
    new=encoded({'schema':'R25_CORE_CONTROLLER_UPGRADE_ACTIVE_V1','approval_sha256':sha(encoded(plan))})
    allowed={binding['control_active_sha256']} if phase=='before' else {sha(new)} if phase=='after' else {binding['control_active_sha256'],sha(new)}
    must(sha(current) in allowed,'publication_repair_controller_pointer')
    if not runtime:revision_stopped(rt)


def applied_publication_repair(rt,value,handoff,*,historical=None):
    marker=json_read(rt.store/'CORE_PUBLICATION_REPAIR_ACTIVE.json',rt.private)
    ident=digest(marker.get('approval_sha256'))
    must(marker=={'schema':PUBLICATION_REPAIR_MARKER,'approval_sha256':ident},'publication_repair_marker')
    folder=rt.root/'runtime/core-publications/controller-upgrades'/ident
    plan=json_read(folder/'approval.json',rt.private,ident);record=json_read(folder/'journal.json',rt.private)
    json_read(folder/'review.json',rt.private,plan['review_evidence_sha256'])
    must(record.get('schema')==PUBLICATION_REPAIR_SCHEMA and record.get('approval_sha256')==ident and
         record.get('phase') in {'VERIFY_INTENT','INSTALLED'},'publication_repair_incomplete')
    verify_publication_repair(rt,plan,'after',runtime=True,historical=historical)
    must(proof_json(historical,rt.preserved()['policy'],rt.private,plan['operational']['policy']['after_sha256'])==value and
         env_values(proof_read(historical,rt.targets()['handoff'][0],rt.private))==handoff,'publication_repair_arguments')
    must(value['upgrade']['core_followup']['schema']=='R25_MANAGED_VMM_CORE_PUBLICATION_REPAIR_V1' and
         value['upgrade']['core_followup']['predecessor_policy_sha256']==plan['operational']['policy']['before_sha256'],
         'publication_repair_policy_binding')
    result=copy.deepcopy(value);result['controllers']['lifecycle_adapter.py']=plan['operational']['lifecycle']['after_sha256']
    return result


# One finite visibility successor. It changes no consumer, accepted policy,
# database schema, VMM service, Community registration or historical proof.
VISIBILITY_SCHEMA = 'R25_CATALOG_VISIBILITY_SUCCESSOR_V1'
VISIBILITY_MARKER = 'R25_CATALOG_VISIBILITY_ACTIVE_V1'
VISIBILITY_MANIFEST = 'a393ff317c50b814acbf0c684fb0f74674840df491babed5a3a6707a90fea5b1'
VISIBILITY_POLICY = 'd1af33be9dd10650998d52c6f7f6a43a1cbb158ccdef8bce398d95598ac49679'
VISIBILITY_PARENT = '07c09799684c1f18683dbe9d326bc4e5738c9b3091c9aa946e626109b17a9d7c'
VISIBILITY_CORE = '96babcf2bf34e135c889d8f3a76a9bac98d908e5'
VISIBILITY_RETENTION = 'cb78ec66b9656548a9b8554cb3dce9b8d653bb3b8982ea7066e6cbdc745511ec'
VISIBILITY_HEADS = {
    'before': {'rows': 13, 'md5': '084bbd9048d5259976fa671e2497ddd7'},
    'after': {'rows': 1, 'md5': 'b7e98d78efe5a2d1ef52f5ecf20fc422'}}


def visibility_paths(rt):
    return {n: rt.targets()[n] for n in ('vmm_controller.py', 'handoff')}


def visibility_handoff(before, controller_sha):
    values = env_values(before)
    line = ('R25_VMM_CONTROLLER_SHA256='+values['R25_VMM_CONTROLLER_SHA256']+'\n').encode()
    must(before.count(line) == 1, 'visibility_handoff_line')
    return before.replace(line, ('R25_VMM_CONTROLLER_SHA256='+digest(controller_sha)+'\n').encode())


def visibility_manifest(raw):
    must(sha(raw) == VISIBILITY_MANIFEST, 'visibility_exact_original_manifest')
    m = json.loads(raw)
    must(len(m['heads']) == 12 and len(m['rows']) == 486 and
         len({x['batch_id'] for x in m['heads']}) == 12 and
         len({x['painting_id'] for x in m['rows']}) == 486,
         'visibility_exact_scope')
    return m


def visibility_retention(old):
    must(old['schema'] == 'R25_CORE_RETAINED_DATA_V1' and
         old['tables']['catalog_batch_current_revisions'] == VISIBILITY_HEADS['before'],
         'visibility_retained_before_image')
    after = copy.deepcopy(old)
    after['tables']['catalog_batch_current_revisions'] = VISIBILITY_HEADS['after']
    return after


def visibility_folder(rt, ident):
    return rt.store/'catalog-visibility'/digest(ident)


def visibility_proof(rt, plan, folder, *, phase='after', historical=None):
    """Validate exactly two controls, then run the entire retained proof chain.

    The historical view is limited to their independently checked before-images.
    No original record or policy is edited and no other live read is substituted.
    """
    must(set(plan) == {'schema','deploy','controller_deploy','review_sha256','manifest_sha256',
        'policy_sha256','parent','current','preserved','files','retention_before','retention_after',
        'preimages_sha256','sql_sha256','restore_sql_sha256','private_owner','host'}, 'visibility_plan_fields')
    must(plan['schema'] == VISIBILITY_SCHEMA and plan['private_owner'] == list(rt.private) and
         plan['manifest_sha256'] == VISIBILITY_MANIFEST and plan['policy_sha256'] == VISIBILITY_POLICY and
         plan['parent'] == VISIBILITY_PARENT and set(plan['files']) == set(visibility_paths(rt)),
         'visibility_supported_predecessor')
    must(phase in ('before','mixed','after'), 'visibility_control_phase')
    manifest = visibility_manifest(read(folder/'manifest.json', rt.private, expected=VISIBILITY_MANIFEST))
    json_read(folder/'review.json', rt.private, digest(plan['review_sha256']))
    before_retention = json_read(Path(plan['retention_before']['path']), rt.private, VISIBILITY_RETENTION)
    must(plan['retention_before']['sha256'] == VISIBILITY_RETENTION and
         plan['retention_after'] == {'path':str(rt.store/'catalog-visibility-retention'/(sha(encoded(visibility_retention(before_retention)))+'.json')),
                                    'sha256':sha(encoded(visibility_retention(before_retention)))},
         'visibility_retention_derivation')
    read(Path(plan['retention_after']['path']), rt.private, expected=plan['retention_after']['sha256'])
    pre = json_read(folder/'preimages.json', rt.private, plan['preimages_sha256'])
    must(sha(visibility_sql(manifest, pre)) == plan['sql_sha256'] and
         sha(visibility_sql(manifest, pre, restore=True)) == plan['restore_sql_sha256'],
         'visibility_sql_derivation')
    read(folder/'delist.sql', rt.private, expected=plan['sql_sha256'])
    read(folder/'restore.sql', rt.private, expected=plan['restore_sql_sha256'])
    oldpolicy = proof_json(historical,rt.preserved()['policy'], rt.private, VISIBILITY_POLICY)
    must(oldpolicy['upgrade']['candidate']['commit_sha'] == VISIBILITY_CORE and
         oldpolicy['upgrade']['compatibility'] == {
             'retention_manifest_path':plan['retention_before']['path'],
             'retention_manifest_sha256':VISIBILITY_RETENTION}, 'visibility_original_policy')
    current = proof_json(historical,rt.preserved()['core-current'], rt.private)
    must(current == plan['current'] and current['release']['commit_sha'] == VISIBILITY_CORE and
         current['release']['artifact_sha256'] == oldpolicy['upgrade']['candidate']['artifact_sha256'],
         'visibility_current_drift')
    tx = current['transaction_id'];must(re.fullmatch('[a-f0-9]{32}',tx), 'visibility_core_transaction')
    journal = json_read(rt.root/'runtime/core-publications/transactions'/tx/'journal.json',rt.private)
    must(journal['phase'] == 'COMMITTED' and journal['candidate'] == current['release'], 'visibility_core_not_committed')
    required = {str(rt.preserved()[n]) for n in ('policy','core-current','original-controller-active')}
    required |= {str(rt.root/'operations/core_release_guard.py'), str(rt.root/'operations/lifecycle_adapter.py'),
                 str(rt.root/'operations/r25-publisher/core_business.py')}
    must(required <= set(plan['preserved']), 'visibility_preserved_inventory')
    for path, entry in plan['preserved'].items():
        must(set(entry) == {'sha256','owner','mode'}, 'visibility_preserved_identity')
        proof_read(historical,Path(path), tuple(entry['owner']), entry['mode'], entry['sha256'])
    _, sources = revision_bundles(rt, plan['deploy'], plan['controller_deploy'])
    must(sources['core_release_guard.py'] == proof_read(historical,rt.root/'operations/core_release_guard.py',rt.scripts,0o700) and
         sources['vmm_lifecycle.py'] == read(rt.targets()['vmm_lifecycle.py'][0],rt.private) and
         sources['vmm_service.py'] == read(rt.targets()['vmm_service.py'][0],rt.private),
         'visibility_consumer_changes_forbidden')
    history = dict(historical or {})
    for name,(path,owner,mode) in visibility_paths(rt).items():
        entry=plan['files'][name]
        must(set(entry)=={'before_sha256','after_sha256'}, 'visibility_target_fields')
        before=read(folder/'before'/name,rt.private,expected=entry['before_sha256'])
        after=read(folder/'after'/name,rt.private,expected=entry['after_sha256'])
        must(after == (sources[name] if name=='vmm_controller.py' else
                      visibility_handoff(before, plan['files']['vmm_controller.py']['after_sha256'])),
             'visibility_exact_control_delta')
        live=proof_read(historical,path,owner,mode)
        must(sha(live) in (set(entry.values()) if phase=='mixed' else {entry[phase+'_sha256']}),
             'visibility_control_drift:'+name)
        history[path]=(folder/'before'/name,rt.private,entry['before_sha256'])
    marker=json_read(rt.store/'CORE_PUBLICATION_REPAIR_ACTIVE.json',rt.private)
    must(marker=={'schema':PUBLICATION_REPAIR_MARKER,'approval_sha256':VISIBILITY_PARENT},
         'visibility_parent_pointer')
    effective=applied_publication_repair(rt,oldpolicy,
        env_values(read(folder/'before/handoff',rt.private)),historical=history)
    return effective


def applied_catalog_visibility(rt, value, handoff, *, historical=None):
    marker=json_read(rt.store/'CATALOG_VISIBILITY_ACTIVE.json',rt.private)
    ident=digest(marker.get('approval_sha256'))
    must(marker=={'schema':VISIBILITY_MARKER,'approval_sha256':ident},'visibility_marker')
    folder=visibility_folder(rt,ident)
    plan=json_read(folder/'approval.json',rt.private,ident)
    state=json_read(folder/'journal.json',rt.private)
    must(state.get('schema')==VISIBILITY_SCHEMA and state.get('approval_sha256')==ident,
         'visibility_journal_binding')
    phase=state.get('phase')
    must(phase in ('CONTROLS_READY','DELIST_VERIFY_INTENT','COMMITTED','RESTORED_VERIFY_INTENT','RESTORED'),
         'visibility_reconciliation_required')
    effective=visibility_proof(rt,plan,folder,historical=historical)
    must(value==proof_json(historical,rt.preserved()['policy'],rt.private,VISIBILITY_POLICY) and
         handoff==env_values(proof_read(historical,rt.targets()['handoff'][0],rt.private)), 'visibility_overlay_arguments')
    if phase in ('DELIST_VERIFY_INTENT','COMMITTED'):
        effective['upgrade']['compatibility']={
            'retention_manifest_path':plan['retention_after']['path'],
            'retention_manifest_sha256':plan['retention_after']['sha256']}
    return effective


# One reviewed Core-only publication after the committed repair/visibility chain.
# The original Community registration and its lifetime restart budget are retained.
KNOWLEDGE_SCHEMA = 'R25_KNOWLEDGE_CORE_PUBLICATION_BINDING_V1'
KNOWLEDGE_MARKER = 'R25_KNOWLEDGE_PUBLICATION_ACTIVE_V1'
KNOWLEDGE_MUTABLE = PUBLICATION_SUCCESSOR_MUTABLE | {'core_acceptance.py'}
COMMUNITY_FILES = frozenset(('community_bundle.py','community_lifecycle.py','community_host.py',
    'community_host_cli.py','community_migration.py','community_supervision.py','r25_storage.py'))


def knowledge_community_bundle(rt, deployment, controller):
    must(set(deployment)=={'repository','ref','commit','run_id','run_attempt','archive_sha256','manifest_sha256'},
         'knowledge_community_deploy_fields')
    must(all(deployment[k]==controller[k] for k in ('repository','ref','commit','run_id','run_attempt')),
         'knowledge_community_same_release_run')
    folder=rt.root/'operations/r25-community-candidates'/digest(deployment['commit'],40)
    raw=read(folder/'community-controller.zip',rt.private,expected=digest(deployment['archive_sha256']))
    mr=read(folder/'manifest.json',rt.private,expected=digest(deployment['manifest_sha256']))
    manifest=json.loads(mr)
    must(manifest.get('schema')=='ARTLIVE_COMMUNITY_CONTROLLER_BUNDLE_V1' and
         all(manifest.get(k)==deployment[k] for k in ('repository','ref','commit','run_id','run_attempt','archive_sha256')),
         'knowledge_community_manifest')
    files=manifest.get('files');must(type(files)is list and len(files)==len(COMMUNITY_FILES) and
        {x['path'] for x in files}==COMMUNITY_FILES,'knowledge_community_inventory')
    bundle=rt.root/'operations/community-controller'/deployment['manifest_sha256']
    info=bundle.lstat()
    must(stat.S_ISDIR(info.st_mode) and not bundle.is_symlink() and
         (info.st_uid,info.st_gid,stat.S_IMODE(info.st_mode))==(*rt.private,0o700),'knowledge_community_bundle_private')
    must({p.name for p in bundle.iterdir()}==COMMUNITY_FILES|{'manifest.json'},'knowledge_community_bundle_inventory')
    must(read(bundle/'manifest.json',rt.private)==mr,'knowledge_community_extracted_manifest')
    sources={}
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        must(len(archive.infolist())==len(COMMUNITY_FILES) and set(archive.namelist())==COMMUNITY_FILES,
             'knowledge_community_archive_inventory')
        for item in files:
            name=item['path'];info=archive.getinfo(name)
            must(info.create_system==3 and info.external_attr>>16==stat.S_IFREG|0o600 and not info.flag_bits&1,
                 'knowledge_community_archive_type')
            value=archive.read(name)
            must(len(value)==item['bytes'] and sha(value)==item['sha256'] and
                 read(bundle/name,rt.private)==value,'knowledge_community_source_binding')
            sources[name]=value
    return bundle,sources


def knowledge_community(rt, deployment, controller, bound=None, *, runtime=False):
    bundle,sources=knowledge_community_bundle(rt,deployment,controller)
    base=rt.root/'runtime/community';marker_raw=read(base/'WATCHDOG.json',rt.private);marker=json_bytes(marker_raw)
    ident=digest(marker.get('plan_sha256'));folder=base/'installations'/ident
    plan=json_read(folder/'approval.json',rt.private,ident)
    must(json_read(base/'ACTIVE.json',rt.private)=={'schema':'ARTLIVE_COMMUNITY_HOST_V1','plan_sha256':ident} and
         json_read(folder/'journal.json',rt.private).get('phase')=='INSTALLED', 'knowledge_community_not_installed')
    oldbundle=rt.root/'operations/community-controller'/digest(marker['controller_manifest_sha256'])
    oldmanifest=json_read(oldbundle/'manifest.json',rt.private,marker['controller_manifest_sha256'])
    must(marker['controller_manifest_sha256']==plan['controller_manifest_sha256'] and
         {x['path'] for x in oldmanifest['files']}==COMMUNITY_FILES,'knowledge_community_original_bundle')
    must(marker['schema']=='ARTLIVE_COMMUNITY_WATCHDOG_V1' and
         marker['cli_sha256']==sha(read(oldbundle/'community_host_cli.py',rt.private)) and
         marker['python_sha256']==plan['runtime']['python']['identity']['sha256'],
         'knowledge_community_registration_binding')
    for item in oldmanifest['files']:
        before=read(oldbundle/item['path'],rt.private,expected=item['sha256'])
        if item['path'] not in {'community_host.py','community_host_cli.py'}:
            must(before==sources[item['path']],'knowledge_community_behavior_unchanged')
    state_raw=read(folder/'watchdog-state.json',rt.private);state=json_bytes(state_raw)
    must(state.get('plan_sha256')==ident and state.get('schema')=='ARTLIVE_COMMUNITY_WATCHDOG_V1' and
         type(state.get('attempts'))is list and 1<=len(state['attempts'])<=3,'knowledge_community_state')
    capture={'deploy':deployment,'plan_sha256':ident,'registration_sha256':sha(marker_raw),
        'active_sha256':sha(read(base/'ACTIVE.json',rt.private)),
        'state_sha256':sha(state_raw),'lease':plan['lease'],
        'cli_sha256':sha(sources['community_host_cli.py'])}
    if bound is not None:
        must(set(bound)==set(capture),'knowledge_community_fields')
        for key in capture:
            if runtime and key=='state_sha256':continue
            must(bound[key]==capture[key],'knowledge_community_identity_drift:'+key)
    if not runtime:
        must(state['desired']=='RUNNING','knowledge_community_must_remain_running')
        read(rt.root/'operations/core_release_guard.py',rt.scripts,0o700,plan['lease']['guard']['sha256'])
    return capture


def capture_knowledge_publication(rt,deploy,community,controller):
    marker_path=rt.store/'KNOWLEDGE_PUBLICATION_ACTIVE.json'
    must(not marker_path.exists() and not marker_path.is_symlink(),'knowledge_already_bound')
    must(rt.fd is not None,'lease_required');revision_stopped(rt);revision_apps_committed(rt)
    old=json_read(rt.preserved()['policy'],rt.private)
    must(old['upgrade']['core_followup']['schema']=='R25_MANAGED_VMM_CORE_PUBLICATION_REPAIR_V1',
         'knowledge_requires_committed_repair')
    visibility=json_read(rt.store/'CATALOG_VISIBILITY_ACTIVE.json',rt.private)
    vid=digest(visibility.get('approval_sha256'));vf=visibility_folder(rt,vid)
    must(json_read(vf/'journal.json',rt.private).get('phase')=='COMMITTED','knowledge_visibility_not_committed')
    applied_catalog_visibility(rt,old,env_values(read(rt.targets()['handoff'][0],rt.private)))
    marker=json_read(rt.store/'CORE_PUBLICATION_REPAIR_ACTIVE.json',rt.private);ident=digest(marker.get('approval_sha256'))
    folder=rt.root/'runtime/core-publications/controller-upgrades'/ident
    must(marker=={'schema':PUBLICATION_REPAIR_MARKER,'approval_sha256':ident} and
         json_read(folder/'journal.json',rt.private).get('phase')=='INSTALLED','knowledge_parent_incomplete')
    names=publication_proof_names(rt)
    must({p.relative_to(folder).as_posix() for p in folder.rglob('*') if not p.is_dir()}==names,'knowledge_parent_inventory')
    current_raw=read(rt.preserved()['core-current'],rt.private);current=json_bytes(current_raw)
    must(all(current['release'][k]==old['upgrade']['candidate'][k] for k in ('commit_sha','artifact_sha256')),
         'knowledge_requires_committed_candidate')
    return {'deploy':deploy,'previous_repair':{'marker':marker,
        'proof_hashes':{n:sha(read(folder/n,rt.private)) for n in sorted(names)}},
        'visibility':{'marker':visibility,'approval_sha256':vid,'journal_sha256':sha(read(vf/'journal.json',rt.private))},
        'core_current_sha256':sha(current_raw),
        'control_active_sha256':sha(read(rt.preserved()['original-controller-active'],rt.private)),
        'community':knowledge_community(rt,community,controller)}


def knowledge_history(rt,plan,phase):
    history=publication_history(rt,plan,phase)
    current=rt.preserved()['core-current']
    folder=rt.root/'runtime/core-publications/controller-upgrades'/sha(encoded(plan))
    saved=folder/'before/KNOWLEDGE_CORE_CURRENT.json';wanted=plan['vmm']['core_current_sha256']
    if saved.exists():
        read(saved,rt.private,expected=wanted);history[current]=(saved,rt.private,wanted)
    else:
        must(phase=='before','knowledge_current_preimage_missing');read(current,rt.private,expected=wanted)
    return history


def verify_knowledge_publication(rt,plan,phase='before',*,runtime=False,historical=None):
    must(plan.get('schema')==KNOWLEDGE_SCHEMA and phase in {'before','mixed','after'},'knowledge_schema')
    must(plan['private_owner']==list(rt.private) and plan['controller_owner']==list(rt.scripts),'knowledge_owners')
    entries={**plan['files'],**plan['operational']};binding=plan['vmm']
    must(set(plan['files'])==set(PUBLICATION_FILES) and set(entries)==set(publication_targets(rt)),'knowledge_inventory')
    must(set(binding)=={'deploy','previous_repair','visibility','core_current_sha256','control_active_sha256','community'},
         'knowledge_binding_fields')
    previous=binding['previous_repair'];marker=previous['marker'];ident=digest(marker.get('approval_sha256'))
    must(set(previous)=={'marker','proof_hashes'} and set(previous['proof_hashes'])==publication_proof_names(rt) and
         marker=={'schema':PUBLICATION_REPAIR_MARKER,'approval_sha256':ident},'knowledge_parent_fields')
    must(json_read(rt.store/'CORE_PUBLICATION_REPAIR_ACTIVE.json',rt.private)==marker,'knowledge_parent_pointer')
    pf=rt.root/'runtime/core-publications/controller-upgrades'/ident
    for name,want in previous['proof_hashes'].items():read(pf/name,rt.private,expected=want)
    parent=json_read(pf/'approval.json',rt.private,ident)
    must(parent['schema']==PUBLICATION_REPAIR_SCHEMA and json_read(pf/'journal.json',rt.private).get('phase')=='INSTALLED' and
         plan['installed_control']=={'approval_sha256':ident,'journal_sha256':previous['proof_hashes']['journal.json']},
         'knowledge_control_parent')
    visibility=binding['visibility'];vid=digest(visibility['approval_sha256']);vf=visibility_folder(rt,vid)
    must(set(visibility)=={'marker','approval_sha256','journal_sha256'} and
         visibility['marker']=={'schema':VISIBILITY_MARKER,'approval_sha256':vid} and
         json_read(rt.store/'CATALOG_VISIBILITY_ACTIVE.json',rt.private)==visibility['marker'] and
         json_read(vf/'journal.json',rt.private,visibility['journal_sha256']).get('phase')=='COMMITTED',
         'knowledge_visibility_drift')
    history=dict(historical or {});history.update(knowledge_history(rt,plan,phase))
    old=proof_json(history,rt.preserved()['policy'],rt.private,entries['policy']['before_sha256'])
    oldhand=proof_read(history,rt.targets()['handoff'][0],rt.private,expected=entries['handoff']['before_sha256'])
    effective=applied_catalog_visibility(rt,old,env_values(oldhand),historical=history)
    _,sources=revision_bundles(rt,binding['deploy'],plan['deploy'])
    for name in PUBLICATION_FILES:
        if name in MODULES:must(entries[name]['after_sha256']==sha(sources[name]),'knowledge_module_sources')
        else:read(rt.root/'operations/r25-controller-candidates'/plan['deploy']['commit']/name,
                  rt.private,expected=entries[name]['after_sha256'])
    for name,entry in entries.items():
        if name not in KNOWLEDGE_MUTABLE:must(entry['before_sha256']==entry['after_sha256'],'knowledge_unrelated_change:'+name)
    must(entries['guard']['after_sha256']==entries['core_release_guard.py']['after_sha256'],'knowledge_same_guard')
    renderer_path=rt.root/'operations/r25-controller-candidates'/plan['deploy']['commit']/'control_overlay.py'
    controller_manifest=json_read(renderer_path.parent/'r25-controller-manifest.json',rt.private,plan['deploy']['manifest_sha256'])
    renderer_digest=next(item['sha256'] for item in controller_manifest['files'] if item['path']=='control_overlay.py')
    renderer_raw=read(renderer_path,rt.private,expected=renderer_digest)
    renderer=importlib.util.module_from_spec(importlib.util.spec_from_file_location('_knowledge_lifecycle_renderer',renderer_path))
    import sys
    sys.modules[renderer.__name__]=renderer
    exec(compile(renderer_raw,str(renderer_path),'exec',dont_inherit=True),renderer.__dict__)
    before=proof_read(history,rt.targets()['lifecycle'][0],rt.scripts,0o700,entries['lifecycle']['before_sha256'])
    must(sha(renderer.render_knowledge_lifecycle(before))==entries['lifecycle']['after_sha256'],'knowledge_lifecycle_render')
    afterhand=oldhand;values=env_values(oldhand)
    for key,name in (('R25_CORE_RELEASE_POLICY_SHA256','policy'),('R25_CORE_RELEASE_GUARD_SHA256','guard'),
                     ('R25_VMM_CONTROLLER_SHA256','vmm_controller.py'),('R25_LIFECYCLE_ADAPTER_SHA256','lifecycle')):
        line=(key+'='+values[key]+'\n').encode();must(afterhand.count(line)==1,'knowledge_handoff_line')
        afterhand=afterhand.replace(line,(key+'='+entries[name]['after_sha256']+'\n').encode())
    must(sha(afterhand)==entries['handoff']['after_sha256'],'knowledge_handoff_render')
    for name,(path,owner,mode) in publication_targets(rt).items():
        raw=proof_read(historical,path,owner,mode);entry=entries[name]
        if runtime and name=='handoff':
            actual,wanted=env_values(raw),env_values(afterhand)
            must(all(actual.get(k)==wanted[k] for k in set(control_handoff_values(afterhand))|{'R25_CORE_RELEASE_POLICY_SHA256'}),
                 'knowledge_runtime_handoff')
        else:must(sha(raw) in (set(entry.values()) if phase=='mixed' else {entry[phase+'_sha256']}),'knowledge_target_drift:'+name)
    active=proof_read(historical,rt.preserved()['original-controller-active'],rt.private)
    new=encoded({'schema':'R25_CORE_CONTROLLER_UPGRADE_ACTIVE_V1','approval_sha256':sha(encoded(plan))})
    must(sha(active) in ({binding['control_active_sha256']} if phase=='before' else {sha(new)} if phase=='after' else
         {binding['control_active_sha256'],sha(new)}),'knowledge_control_pointer')
    knowledge_community(rt,binding['community']['deploy'],plan['deploy'],binding['community'],runtime=runtime or phase!='before')
    if not runtime:revision_stopped(rt)
    return effective


def knowledge_current(rt,plan,value,*,historical=None):
    """Historical visibility proof never substitutes actual new Core identity."""
    current_raw=proof_read(historical,rt.preserved()['core-current'],rt.private);current=json_bytes(current_raw)
    release=current.get('release');baseline=plan['current_release'];candidate=value['upgrade']['candidate']
    must(current.get('schema')=='R25_CORE_CURRENT_V1' and type(release)is dict,'knowledge_current_schema')
    record_path=rt.root/'runtime/core-publications/releases'/(digest(release['artifact_sha256'])+'-'+digest(release['commit_sha'],40))/'record.json'
    record=json_read(record_path,rt.private,digest(release['accepted_record_sha256']))
    if release==baseline:
        must(record['policy_sha256']==plan['operational']['policy']['before_sha256'] and
             all(record[k]==release[k] for k in ('commit_sha','artifact_sha256')) and
             sha(current_raw)==plan['vmm']['core_current_sha256'],'knowledge_baseline_record')
    else:
        must(all(record.get(k)==v for k,v in candidate.items()) and
             all(release.get(k)==candidate[k] for k in ('commit_sha','artifact_sha256')) and
             record['policy_sha256']==plan['operational']['policy']['after_sha256'],'knowledge_unapproved_current')
    tx=digest(current.get('transaction_id'),32)
    journal=json_read(rt.root/'runtime/core-publications/transactions'/tx/'journal.json',rt.private)
    must(journal.get('schema')=='R25_CORE_TRANSACTION_V1' and
         journal.get('transaction_id')==journal.get('snapshot_id')==tx and
         (release==baseline or journal.get('current')==baseline) and
         journal.get('candidate')==release and journal.get('phase') in {
         'CURRENT_COMMIT_INTENT','COMMITTED','RECOVERY_REQUIRED','RESTORE_STOP_INTENT','RESTORE_STOPPED','RESTORE_INTENT'},
         'knowledge_current_transaction')


def applied_knowledge_publication(rt,value,handoff,*,historical=None):
    marker=json_read(rt.store/'KNOWLEDGE_PUBLICATION_ACTIVE.json',rt.private);ident=digest(marker.get('approval_sha256'))
    must(marker=={'schema':KNOWLEDGE_MARKER,'approval_sha256':ident},'knowledge_marker')
    folder=rt.root/'runtime/core-publications/controller-upgrades'/ident
    plan=json_read(folder/'approval.json',rt.private,ident);record=json_read(folder/'journal.json',rt.private)
    json_read(folder/'review.json',rt.private,plan['review_evidence_sha256'])
    must(record.get('schema')==KNOWLEDGE_SCHEMA and record.get('approval_sha256')==ident and
         record.get('phase') in {'VERIFY_INTENT','INSTALLED'},'knowledge_incomplete')
    old=verify_knowledge_publication(rt,plan,'after',runtime=True,historical=historical)
    must(proof_json(historical,rt.preserved()['policy'],rt.private,plan['operational']['policy']['after_sha256'])==value and
         env_values(proof_read(historical,rt.targets()['handoff'][0],rt.private))==handoff,'knowledge_arguments')
    must(value['upgrade']['core_followup']['schema']=='R25_KNOWLEDGE_CORE_PUBLICATION_V1' and
         value['upgrade']['core_followup']['predecessor_policy_sha256']==plan['operational']['policy']['before_sha256'] and
         value['upgrade']['compatibility']==old['upgrade']['compatibility'],'knowledge_retention_preserved')
    knowledge_current(rt,plan,value,historical=historical)
    result=copy.deepcopy(value);result['controllers']['lifecycle_adapter.py']=plan['operational']['lifecycle']['after_sha256']
    return result


STUDIO_SCHEMA = 'R25_STUDIO_CORE_PUBLICATION_BINDING_V1'
STUDIO_MARKER = 'R25_STUDIO_PUBLICATION_ACTIVE_V1'
STUDIO_MUTABLE = KNOWLEDGE_MUTABLE | {'assistant_release.py','assistant_runtime.py','assistant_backup.py'}


def studio_community(rt, deployment, controller, parent):
    _,sources=knowledge_community_bundle(rt,deployment,controller)
    previous,_=knowledge_community_bundle(rt,parent['community_deploy'],parent['controller_deploy'])
    for name in COMMUNITY_FILES-{'community_host.py','community_host_cli.py','community_supervision.py'}:
        must(read(previous/name,rt.private)==sources[name],'studio_unrelated_community_module')
    # Existing supervision policy remains exact; the release successor is additive.
    before=read(previous/'community_supervision.py',rt.private)
    must(sources['community_supervision.py']==before or
         sources['community_supervision.py'].split(b'\n\nRELEASE_SCHEMA =',1)[0].rstrip()==before.rstrip(),
         'studio_supervision_policy_changed')
    return {'deploy':deployment,'cli_sha256':sha(sources['community_host_cli.py']),
            'plan_sha256':parent['legacy']['plan_sha256'],
            'registration_sha256':parent['legacy']['registration_sha256']}


def capture_studio_publication(rt,deploy,community,controller):
    marker=rt.store/'STUDIO_PUBLICATION_ACTIVE.json'
    must(not marker.exists() and not marker.is_symlink(),'studio_already_bound')
    old=json_read(rt.preserved()['policy'],rt.private)
    applied_community_supervision(rt,old,env_values(read(rt.targets()['handoff'][0],rt.private)))
    current_raw=read(rt.preserved()['core-current'],rt.private);current=json_bytes(current_raw)
    must(all(current['release'][k]==old['upgrade']['candidate'][k] for k in ('commit_sha','artifact_sha256')),
         'studio_requires_committed_knowledge_core')
    tx=digest(current['transaction_id'],32)
    must(json_read(rt.root/'runtime/core-publications/transactions'/tx/'journal.json',rt.private)['phase']=='COMMITTED',
         'studio_core_not_committed')
    marker=json_read(rt.store/'COMMUNITY_SUPERVISION_ACTIVE.json',rt.private)
    ident=digest(marker['approval_sha256']);folder=community_upgrade_folder(rt,ident)
    parent=json_read(folder/'approval.json',rt.private,ident)
    return {'deploy':deploy,'supervision':{'marker':marker,'journal_sha256':sha(read(folder/'journal.json',rt.private))},
            'community':studio_community(rt,community,controller,parent),
            'core_current_sha256':sha(current_raw),
            'control_active_sha256':sha(read(rt.preserved()['original-controller-active'],rt.private))}


def verify_studio_publication(rt,plan,phase='before',*,runtime=False,historical=None):
    must(plan.get('schema')==STUDIO_SCHEMA and phase in {'before','mixed','after'},'studio_schema')
    must(plan['private_owner']==list(rt.private) and plan['controller_owner']==list(rt.scripts),'studio_owners')
    entries={**plan['files'],**plan['operational']};binding=plan['vmm'];targets=publication_targets(rt)
    must(set(plan['files'])==set(PUBLICATION_FILES) and set(entries)==set(targets),'studio_inventory')
    must(set(binding)=={'deploy','supervision','community','core_current_sha256','control_active_sha256'},'studio_binding_fields')
    folder=rt.root/'runtime/core-publications/controller-upgrades'/sha(encoded(plan))
    supervision=binding['supervision'];marker=supervision['marker'];parent_id=digest(marker.get('approval_sha256'))
    must(set(supervision)=={'marker','journal_sha256'} and
         marker=={'schema':COMMUNITY_UPGRADE_SCHEMA,'approval_sha256':parent_id} and
         json_read(rt.store/'COMMUNITY_SUPERVISION_ACTIVE.json',rt.private)==marker,'studio_supervision_pointer')
    parent_folder=community_upgrade_folder(rt,parent_id)
    parent=json_read(parent_folder/'approval.json',rt.private,parent_id)
    must(json_read(parent_folder/'journal.json',rt.private,supervision['journal_sha256'])==dict(marker,phase='INSTALLED'),
         'studio_supervision_incomplete')
    must(studio_community(rt,binding['community']['deploy'],plan['deploy'],parent)==binding['community'],
         'studio_community_binding')
    _,sources=revision_bundles(rt,binding['deploy'],plan['deploy'])
    for name in PUBLICATION_FILES:
        if name in MODULES:must(entries[name]['after_sha256']==sha(sources[name]),'studio_module_sources')
        else:read(rt.root/'operations/r25-controller-candidates'/plan['deploy']['commit']/name,rt.private,
                  expected=entries[name]['after_sha256'])
    for name,entry in entries.items():
        must(set(entry)=={'before_sha256','after_sha256'},'studio_entry_fields')
        for value in entry.values():digest(value)
        if name not in STUDIO_MUTABLE:must(entry['before_sha256']==entry['after_sha256'],'studio_unrelated_change:'+name)
    history=dict(historical or {});before={}
    for name,(path,owner,mode) in targets.items():
        saved=folder/'before'/name;entry=entries[name]
        if saved.exists():
            before[name]=read(saved,rt.private,expected=entry['before_sha256'])
            history[path]=(saved,rt.private,entry['before_sha256'])
        else:
            must(phase=='before','studio_missing_preimage')
            before[name]=read(path,owner,mode,entry['before_sha256'])
        actual=proof_read(historical,path,owner,mode)
        if runtime and name=='handoff':
            # Web can advance selection fields; all control hashes remain bound.
            actual_env=env_values(actual)
            expected_env=env_values(studio_handoff(before['handoff'],entries))
            must(control_handoff_values(actual)==control_handoff_values(studio_handoff(before['handoff'],entries)) and
                 actual_env.get('R25_CORE_RELEASE_POLICY_SHA256')==expected_env.get('R25_CORE_RELEASE_POLICY_SHA256'),
                 'studio_runtime_handoff')
        else:must(sha(actual) in (set(entry.values()) if phase=='mixed' else {entry[phase+'_sha256']}), 'studio_target_drift:'+name)
    for name,key,filename in [('core-current','core_current_sha256','STUDIO_CORE_CURRENT.json'),
                              ('original-controller-active','control_active_sha256','CONTROL_UPGRADE_ACTIVE.json')]:
        path=rt.preserved()[name];saved=folder/'before'/filename;expected=binding[key]
        if saved.exists():
            read(saved,rt.private,expected=expected);history[path]=(saved,rt.private,expected)
        else:must(phase=='before','studio_missing_parent_current');proof_read(historical,path,rt.private,expected=expected)
    effective=applied_community_supervision(rt,json_bytes(before['policy']),env_values(before['handoff']),historical=history)
    must(effective['upgrade']['core_followup']['schema']=='R25_KNOWLEDGE_CORE_PUBLICATION_V1','studio_parent_schema')
    renderer_path=rt.root/'operations/r25-controller-candidates'/plan['deploy']['commit']/'control_overlay.py'
    manifest=json_read(renderer_path.parent/'r25-controller-manifest.json',rt.private,plan['deploy']['manifest_sha256'])
    wanted=next(i['sha256'] for i in manifest['files'] if i['path']=='control_overlay.py')
    raw=read(renderer_path,rt.private,expected=wanted)
    renderer=importlib.util.module_from_spec(importlib.util.spec_from_file_location('_studio_renderer',renderer_path))
    sys.modules[renderer.__name__]=renderer;exec(compile(raw,str(renderer_path),'exec',dont_inherit=True),renderer.__dict__)
    must(sha(renderer.render_studio_lifecycle(before['lifecycle']))==entries['lifecycle']['after_sha256'],'studio_lifecycle_render')
    must(sha(studio_handoff(before['handoff'],entries))==entries['handoff']['after_sha256'],'studio_handoff_render')
    must(entries['guard']['after_sha256']==entries['core_release_guard.py']['after_sha256'],'studio_same_guard')
    active=proof_read(historical,rt.preserved()['original-controller-active'],rt.private)
    next_active=encoded({'schema':'R25_CORE_CONTROLLER_UPGRADE_ACTIVE_V1','approval_sha256':sha(encoded(plan))})
    must(sha(active) in ({binding['control_active_sha256']} if phase=='before' else {sha(next_active)} if phase=='after'
                         else {binding['control_active_sha256'],sha(next_active)}),'studio_control_pointer')
    if not runtime:revision_stopped(rt)
    return effective


def studio_handoff(before,entries):
    after=before;values=env_values(before)
    for key,name in [('R25_CORE_RELEASE_POLICY_SHA256','policy'),('R25_CORE_RELEASE_GUARD_SHA256','guard'),
                     ('R25_LIFECYCLE_ADAPTER_SHA256','lifecycle'),('R25_VMM_CONTROLLER_SHA256','vmm_controller.py')]:
        line=(key+'='+values[key]+'\n').encode();must(after.count(line)==1,'studio_handoff_line')
        after=after.replace(line,(key+'='+entries[name]['after_sha256']+'\n').encode())
    return after


def applied_studio_publication(rt,value,handoff,*,historical=None):
    marker=json_read(rt.store/'STUDIO_PUBLICATION_ACTIVE.json',rt.private);ident=digest(marker.get('approval_sha256'))
    must(marker=={'schema':STUDIO_MARKER,'approval_sha256':ident},'studio_marker')
    folder=rt.root/'runtime/core-publications/controller-upgrades'/ident
    plan=json_read(folder/'approval.json',rt.private,ident);record=json_read(folder/'journal.json',rt.private)
    json_read(folder/'review.json',rt.private,plan['review_evidence_sha256'])
    must(record.get('schema')==STUDIO_SCHEMA and record.get('approval_sha256')==ident and
         record.get('phase') in {'VERIFY_INTENT','INSTALLED'},'studio_incomplete')
    previous=verify_studio_publication(rt,plan,'after',runtime=True,historical=historical)
    must(proof_json(historical,rt.preserved()['policy'],rt.private,plan['operational']['policy']['after_sha256'])==value and
         env_values(proof_read(historical,rt.targets()['handoff'][0],rt.private))==handoff,'studio_arguments')
    must(value['upgrade']['core_followup']['schema']=='R25_STUDIO_CORE_PUBLICATION_V1' and
         value['upgrade']['core_followup']['predecessor_policy_sha256']==plan['operational']['policy']['before_sha256'] and
         value['upgrade']['compatibility']==previous['upgrade']['compatibility'],'studio_retention_preserved')
    knowledge_current(rt,plan,value,historical=historical)
    result=copy.deepcopy(value);result['controllers']['lifecycle_adapter.py']=plan['operational']['lifecycle']['after_sha256']
    return result


REFERENCE_SCHEMA = 'R25_REFERENCE_CORE_PUBLICATION_BINDING_V1'
REFERENCE_MARKER = 'R25_REFERENCE_PUBLICATION_ACTIVE_V1'


def reference_community(rt, deployment, controller, parent):
    """Bind the committed first replacement without rewriting its old proof."""
    _, sources = knowledge_community_bundle(rt, deployment, controller)
    previous = parent['vmm']['community']
    _, old = knowledge_community_bundle(rt, previous['deploy'], parent['deploy'])
    for name in ('community_supervision.py', 'r25_storage.py'):
        must(sources[name] == old[name], 'reference_supervision_policy_changed')
    base = rt.root/'runtime/community/installations'/digest(previous['plan_sha256'])
    pointer = json_read(base/'RELEASE_ACTIVE.json', rt.private)
    ident = digest(pointer.get('plan_sha256'))
    must(pointer == {'schema':'ARTLIVE_COMMUNITY_PACKAGE_UPGRADE_V1','plan_sha256':ident},
         'reference_package_predecessor')
    folder = base/'package-upgrades'/ident
    plan = json_read(folder/'approval.json', rt.private, ident)
    receipt = json_read(folder/'journal.json', rt.private)
    must(plan['schema'] == receipt['schema'] == pointer['schema'] and
         receipt['plan_sha256'] == ident and receipt['phase'] == 'COMMITTED' and
         plan['original_plan_sha256'] == previous['plan_sha256'],
         'reference_committed_package_required')
    read(rt.root/'runtime/community/WATCHDOG.json', rt.private,
         expected=previous['registration_sha256'])
    return {'deploy':deployment,'cli_sha256':sha(sources['community_host_cli.py']),
            'plan_sha256':previous['plan_sha256'],
            'registration_sha256':previous['registration_sha256'],
            'package':{'marker_sha256':sha(read(base/'RELEASE_ACTIVE.json',rt.private)),
                       'plan_sha256':ident,'journal_sha256':sha(read(folder/'journal.json',rt.private))}}


def capture_reference_publication(rt, deploy, community, controller):
    marker = rt.store/'REFERENCE_PUBLICATION_ACTIVE.json'
    must(not marker.exists() and not marker.is_symlink(), 'reference_already_bound')
    must(rt.fd is not None, 'lease_required')
    revision_stopped(rt);revision_apps_committed(rt)
    old = json_read(rt.preserved()['policy'], rt.private)
    applied_studio_publication(rt, old, env_values(read(rt.targets()['handoff'][0],rt.private)))
    current_raw = read(rt.preserved()['core-current'], rt.private)
    current = json_bytes(current_raw)
    must(all(current['release'][k] == old['upgrade']['candidate'][k]
             for k in ('commit_sha','artifact_sha256')), 'reference_requires_committed_studio_core')
    tx = digest(current['transaction_id'],32)
    must(json_read(rt.root/'runtime/core-publications/transactions'/tx/'journal.json',rt.private)['phase']
         == 'COMMITTED','reference_core_not_committed')
    studio = json_read(rt.store/'STUDIO_PUBLICATION_ACTIVE.json',rt.private)
    ident = digest(studio.get('approval_sha256'))
    must(studio == {'schema':STUDIO_MARKER,'approval_sha256':ident},'reference_studio_pointer')
    folder = rt.root/'runtime/core-publications/controller-upgrades'/ident
    parent = json_read(folder/'approval.json',rt.private,ident)
    return {'deploy':deploy,
            'studio':{'marker':studio,'journal_sha256':sha(read(folder/'journal.json',rt.private))},
            'community':reference_community(rt,community,controller,parent),
            'core_current_sha256':sha(current_raw),
            'control_active_sha256':sha(read(rt.preserved()['original-controller-active'],rt.private))}


def verify_reference_publication(rt, plan, phase='before', *, runtime=False, historical=None):
    must(plan.get('schema') == REFERENCE_SCHEMA and phase in {'before','mixed','after'},'reference_schema')
    must(plan['private_owner'] == list(rt.private) and plan['controller_owner'] == list(rt.scripts),
         'reference_owners')
    entries = {**plan['files'],**plan['operational']};binding=plan['vmm']
    targets = publication_targets(rt)
    must(set(plan['files']) == set(PUBLICATION_FILES) and set(entries) == set(targets),
         'reference_inventory')
    must(set(binding) == {'deploy','studio','community','core_current_sha256','control_active_sha256'},
         'reference_binding_fields')
    studio = binding['studio'];ident=digest(studio['marker'].get('approval_sha256'))
    must(set(studio) == {'marker','journal_sha256'} and
         studio['marker'] == {'schema':STUDIO_MARKER,'approval_sha256':ident} and
         json_read(rt.store/'STUDIO_PUBLICATION_ACTIVE.json',rt.private) == studio['marker'],
         'reference_studio_parent')
    parent_folder=rt.root/'runtime/core-publications/controller-upgrades'/ident
    parent=json_read(parent_folder/'approval.json',rt.private,ident)
    journal=json_read(parent_folder/'journal.json',rt.private,studio['journal_sha256'])
    must(parent['schema'] == journal['schema'] == STUDIO_SCHEMA and journal['phase'] == 'INSTALLED'
         and journal['approval_sha256'] == ident and plan['installed_control'] ==
         {'approval_sha256':ident,'journal_sha256':studio['journal_sha256']},'reference_studio_incomplete')
    must(reference_community(rt,binding['community']['deploy'],plan['deploy'],parent) == binding['community'],
         'reference_community_binding')
    _, sources=revision_bundles(rt,binding['deploy'],plan['deploy'])
    folder=rt.root/'runtime/core-publications/controller-upgrades'/sha(encoded(plan))
    history=dict(historical or {});before={}
    for name,entry in entries.items():
        must(set(entry) == {'before_sha256','after_sha256'},'reference_entry_fields')
        for value in entry.values():digest(value)
        if name not in KNOWLEDGE_MUTABLE:
            must(entry['before_sha256'] == entry['after_sha256'],'reference_unrelated_change:'+name)
    for name in PUBLICATION_FILES:
        if name in MODULES:
            must(entries[name]['after_sha256'] == sha(sources[name]),'reference_module_sources')
        else:
            read(rt.root/'operations/r25-controller-candidates'/plan['deploy']['commit']/name,
                 rt.private,expected=entries[name]['after_sha256'])
    for name,(path,owner,mode) in targets.items():
        saved=folder/'before'/name;entry=entries[name]
        if saved.exists():
            before[name]=read(saved,rt.private,expected=entry['before_sha256'])
            history[path]=(saved,rt.private,entry['before_sha256'])
        else:
            must(phase == 'before','reference_missing_preimage')
            before[name]=read(path,owner,mode,entry['before_sha256'])
        actual=proof_read(historical,path,owner,mode)
        if runtime and name == 'handoff':
            wanted=studio_handoff(before['handoff'],entries)
            must(control_handoff_values(actual) == control_handoff_values(wanted) and
                 env_values(actual).get('R25_CORE_RELEASE_POLICY_SHA256') ==
                 env_values(wanted).get('R25_CORE_RELEASE_POLICY_SHA256'),'reference_runtime_handoff')
        else:
            must(sha(actual) in (set(entry.values()) if phase == 'mixed' else
                                {entry[phase+'_sha256']}),'reference_target_drift:'+name)
    for name,key,leaf in [('core-current','core_current_sha256','REFERENCE_CORE_CURRENT.json'),
                          ('original-controller-active','control_active_sha256','CONTROL_UPGRADE_ACTIVE.json')]:
        path=rt.preserved()[name];saved=folder/'before'/leaf;wanted=binding[key]
        if saved.exists():
            read(saved,rt.private,expected=wanted);history[path]=(saved,rt.private,wanted)
        else:
            must(phase == 'before','reference_missing_parent_current')
            read(path,rt.private,expected=wanted)
    previous=applied_studio_publication(rt,json_bytes(before['policy']),env_values(before['handoff']),
                                        historical=history)
    must(previous['upgrade']['core_followup']['schema'] == 'R25_STUDIO_CORE_PUBLICATION_V1',
         'reference_parent_schema')
    renderer_path=rt.root/'operations/r25-controller-candidates'/plan['deploy']['commit']/'control_overlay.py'
    manifest=json_read(renderer_path.parent/'r25-controller-manifest.json',rt.private,
                       plan['deploy']['manifest_sha256'])
    wanted=next(i['sha256'] for i in manifest['files'] if i['path'] == 'control_overlay.py')
    raw=read(renderer_path,rt.private,expected=wanted)
    renderer=importlib.util.module_from_spec(importlib.util.spec_from_file_location('_reference_renderer',renderer_path))
    sys.modules[renderer.__name__]=renderer
    exec(compile(raw,str(renderer_path),'exec',dont_inherit=True),renderer.__dict__)
    must(sha(renderer.render_reference_lifecycle(before['lifecycle'])) == entries['lifecycle']['after_sha256'],
         'reference_lifecycle_render')
    must(sha(studio_handoff(before['handoff'],entries)) == entries['handoff']['after_sha256'] and
         entries['guard']['after_sha256'] == entries['core_release_guard.py']['after_sha256'],
         'reference_control_render')
    current=proof_read(historical,rt.preserved()['original-controller-active'],rt.private)
    after=encoded({'schema':'R25_CORE_CONTROLLER_UPGRADE_ACTIVE_V1','approval_sha256':sha(encoded(plan))})
    must(sha(current) in ({binding['control_active_sha256']} if phase == 'before' else
         {sha(after)} if phase == 'after' else {binding['control_active_sha256'],sha(after)}),
         'reference_control_pointer')
    if not runtime:revision_stopped(rt)
    return previous


def applied_reference_publication(rt, value, handoff, *, historical=None):
    marker=json_read(rt.store/'REFERENCE_PUBLICATION_ACTIVE.json',rt.private)
    ident=digest(marker.get('approval_sha256'))
    must(marker == {'schema':REFERENCE_MARKER,'approval_sha256':ident},'reference_marker')
    folder=rt.root/'runtime/core-publications/controller-upgrades'/ident
    plan=json_read(folder/'approval.json',rt.private,ident)
    record=json_read(folder/'journal.json',rt.private)
    json_read(folder/'review.json',rt.private,plan['review_evidence_sha256'])
    must(record.get('schema') == REFERENCE_SCHEMA and record.get('approval_sha256') == ident and
         record.get('phase') in {'VERIFY_INTENT','INSTALLED'},'reference_incomplete')
    previous=verify_reference_publication(rt,plan,'after',runtime=True,historical=historical)
    must(proof_json(historical,rt.preserved()['policy'],rt.private,plan['operational']['policy']['after_sha256']) == value
         and env_values(proof_read(historical,rt.targets()['handoff'][0],rt.private)) == handoff,'reference_arguments')
    must(value['upgrade']['core_followup']['schema'] == 'R25_REFERENCE_CORE_PUBLICATION_V1' and
         value['upgrade']['core_followup']['predecessor_policy_sha256'] ==
         plan['operational']['policy']['before_sha256'] and
         value['upgrade']['assistant']['migrations'] == previous['upgrade']['assistant']['migrations'] and
         value['upgrade']['compatibility'] == previous['upgrade']['compatibility'],
         'reference_retention_preserved')
    knowledge_current(rt,plan,value,historical=historical)
    result=copy.deepcopy(value)
    result['controllers']['lifecycle_adapter.py']=plan['operational']['lifecycle']['after_sha256']
    return result


COMMUNITY_UPGRADE_SCHEMA = 'R25_COMMUNITY_SUPERVISION_UPGRADE_V1'
COMMUNITY_UPGRADE_TARGETS = ('vmm_controller.py','lifecycle','handoff')


def community_upgrade_lease(rt):
    read(rt.lock,rt.private)
    info=rt.lock.stat()
    if rt.fd is not None:
        held=os.fstat(rt.fd)
        must((held.st_dev,held.st_ino)==(info.st_dev,info.st_ino),'community_upgrade_lease_replaced')
    return {'device':info.st_dev,'inode':info.st_ino}


def community_upgrade_folder(rt, ident):
    return rt.store/'community-supervision'/digest(ident)


def community_upgrade_legacy(rt, expected=None, *, before=False):
    base=rt.root/'runtime/community'
    registration=read(base/'WATCHDOG.json',rt.private);marker=json_bytes(registration)
    ident=digest(marker.get('plan_sha256'));folder=base/'installations'/ident
    plan=json_read(folder/'approval.json',rt.private,ident)
    state_raw=read(folder/'watchdog-state.json',rt.private);state=json_bytes(state_raw)
    must(marker['schema']=='ARTLIVE_COMMUNITY_WATCHDOG_V1'
         and marker['controller_manifest_sha256']==plan['controller_manifest_sha256']
         and state['schema']=='ARTLIVE_COMMUNITY_WATCHDOG_V1' and state['plan_sha256']==ident
         and state['desired']=='STOPPED' and state['reason']=='RESTART_BUDGET_EXHAUSTED'
         and state['unhealthy'] is None and len(state['attempts'])==3
         and len(set(state['attempts']))==3,'community_upgrade_exhausted_predecessor')
    active=read(base/'ACTIVE.json',rt.private);installed=read(folder/'journal.json',rt.private)
    must(json_bytes(active)=={'schema':'ARTLIVE_COMMUNITY_HOST_V1','plan_sha256':ident}
         and json_bytes(installed).get('phase')=='INSTALLED','community_upgrade_original_installation')
    runs={}
    for operation in state['attempts']:
        digest(operation,32)
        raw=read(folder/'process'/('run-'+operation+'.json'),rt.private);record=json_bytes(raw)
        must(record['operation_id']==operation and record['phase'] in ('STOPPED','EXITED')
             and type(record['process']) is dict,'community_upgrade_terminal_history')
        if before:
            saved=record['process']
            must(type(saved.get('pid')) is int and saved['pid']>0
                 and type(saved.get('ticks')) is str and saved['ticks'].isdigit()
                 and type(saved.get('boot_id')) is str,'community_upgrade_process_identity')
            try:
                raw_stat=(Path('/proc')/str(saved['pid'])/'stat').read_text()
            except FileNotFoundError:raw_stat=None
            if raw_stat is not None:
                fields=raw_stat[raw_stat.rfind(')')+2:].split()
                boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip()
                must(fields[0]=='Z' or fields[19]!=saved['ticks'] or boot!=saved['boot_id'],
                     'community_upgrade_recorded_process_alive')
        runs[operation]={'record_sha256':sha(raw),
            'log_sha256':sha(read(folder/'process'/('run-'+operation+'.log'),rt.private))}
    current=read(folder/'process/current.json',rt.private)
    if before:
        must(json_bytes(current)=={'operation_id':state['attempts'][-1]},'community_upgrade_current_receipt')
        port=plan['service']['port']
        for source in ('/proc/net/tcp','/proc/net/tcp6'):
            for line in Path(source).read_text().splitlines()[1:]:
                fields=line.split()
                must(not (fields[3]=='0A' and int(fields[1].rsplit(':',1)[1],16)==port),
                     'community_upgrade_foreign_listener')
    observed={'plan_sha256':ident,'registration_sha256':sha(registration),'active_sha256':sha(active),
              'installation_sha256':sha(installed),'state_sha256':sha(state_raw),
              'current_sha256':sha(current),'runs':runs}
    if expected is not None:
        must(set(expected)==set(observed),'community_upgrade_legacy_fields')
        for key,value in observed.items():
            if key!='current_sha256' or before:
                must(expected[key]==value,'community_upgrade_legacy_drift:'+key)
    return observed


def community_upgrade_sources(rt, plan, *, historical=None):
    formal,sources=revision_bundles(rt,plan['deploy'],plan['controller_deploy'])
    _,community=knowledge_community_bundle(rt,plan['community_deploy'],plan['controller_deploy'])
    parent=json_read(rt.root/'runtime/core-publications/controller-upgrades'/plan['knowledge_approval_sha256']/'approval.json',
                     rt.private,plan['knowledge_approval_sha256'])
    # Every unrelated VMM module remains the installed predecessor's exact bytes.
    for name in MODULES:
        if name!='vmm_controller.py':
            target=rt.targets()['publisher-guard' if name=='core_release_guard.py' else name]
            must(proof_read(historical,target[0],target[1],target[2])==sources[name],'community_upgrade_unrelated_vmm_change')
    _,previous=knowledge_community_bundle(rt,parent['vmm']['community']['deploy'],parent['deploy'])
    for name in COMMUNITY_FILES-{'community_supervision.py','community_host.py','community_host_cli.py'}:
        must(previous[name]==community[name],'community_upgrade_unrelated_community_change')
    must(community['community_supervision.py']==previous['community_supervision.py'] or
         community['community_supervision.py'].split(b'\n\nRECOVERY_SCHEMA =',1)[0].rstrip()==previous['community_supervision.py'].rstrip(),
         'community_upgrade_legacy_policy_unchanged')
    must(plan['community_cli_sha256']==sha(community['community_host_cli.py']),'community_upgrade_cli_binding')
    renderer_path=rt.root/'operations/r25-controller-candidates'/plan['controller_deploy']['commit']/'control_overlay.py'
    manifest=json_read(renderer_path.parent/'r25-controller-manifest.json',rt.private,plan['controller_deploy']['manifest_sha256'])
    wanted=next(i['sha256'] for i in manifest['files'] if i['path']=='control_overlay.py')
    raw=read(renderer_path,rt.private,expected=wanted)
    renderer=importlib.util.module_from_spec(importlib.util.spec_from_file_location('_community_upgrade_renderer',renderer_path))
    sys.modules[renderer.__name__]=renderer
    exec(compile(raw,str(renderer_path),'exec',dont_inherit=True),renderer.__dict__)
    return formal,sources,renderer


def community_upgrade_render(rt, plan, before, *, historical=None):
    _,sources,renderer=community_upgrade_sources(rt,plan,historical=historical)
    after={'vmm_controller.py':sources['vmm_controller.py'],
           'lifecycle':renderer.render_community_recovery_lifecycle(before['lifecycle'])}
    handoff=before['handoff'];values=env_values(handoff)
    for key,name in [('R25_VMM_CONTROLLER_SHA256','vmm_controller.py'),('R25_LIFECYCLE_ADAPTER_SHA256','lifecycle')]:
        line=(key+'='+values[key]+'\n').encode()
        must(handoff.count(line)==1,'community_upgrade_handoff_line')
        handoff=handoff.replace(line,(key+'='+sha(after[name])+'\n').encode())
    after['handoff']=handoff
    return after


def community_upgrade_verify(rt, plan, folder, phase, *, runtime=False, historical=None):
    must(set(plan)=={'schema','deploy','controller_deploy','community_deploy','community_cli_sha256',
         'knowledge_approval_sha256','review_evidence_sha256','legacy','preserved','files','lease'}
         and plan['schema']==COMMUNITY_UPGRADE_SCHEMA and phase in ('before','mixed','after'),
         'community_upgrade_plan')
    ident=sha(encoded(plan))
    must(plan['lease']==community_upgrade_lease(rt),'community_upgrade_lease_replaced')
    marker=json_read(rt.store/'KNOWLEDGE_PUBLICATION_ACTIVE.json',rt.private)
    must(marker=={'schema':KNOWLEDGE_MARKER,'approval_sha256':digest(plan['knowledge_approval_sha256'])},
         'community_upgrade_knowledge_parent')
    parent_folder=rt.root/'runtime/core-publications/controller-upgrades'/plan['knowledge_approval_sha256']
    must(json_read(parent_folder/'journal.json',rt.private).get('phase')=='INSTALLED',
         'community_upgrade_parent_incomplete')
    community_upgrade_legacy(rt,plan['legacy'],before=phase=='before')
    must(set(plan['preserved'])==set(rt.preserved()),'community_upgrade_preserved_inventory')
    for name,path in rt.preserved().items():
        # Installation pins every preimage. Afterwards the retained guards own
        # live release/rollback and PID validation, as in require_context().
        if runtime and name not in {'policy','original-controller-active'}:continue
        proof_read(historical,path,rt.private,expected=plan['preserved'][name])
    must(set(plan['files'])==set(COMMUNITY_UPGRADE_TARGETS),'community_upgrade_target_inventory')
    before={};history=dict(historical or {})
    for name in COMMUNITY_UPGRADE_TARGETS:
        entry=plan['files'][name]
        must(set(entry)=={'before_sha256','after_sha256'},'community_upgrade_target_fields')
        digest(entry['before_sha256']);digest(entry['after_sha256'])
        path,owner,mode=rt.targets()[name]
        saved=folder/'before'/name
        if saved.exists():
            before[name]=read(saved,rt.private,expected=entry['before_sha256'])
            history[path]=(saved,rt.private,entry['before_sha256'])
        else:
            must(phase=='before','community_upgrade_missing_preimage')
            before[name]=read(path,owner,mode,entry['before_sha256'])
        actual=proof_read(historical,path,owner,mode)
        if runtime and name=='handoff':
            # Web selection fields may legitimately advance after this upgrade.
            expected=read(folder/'after/handoff',rt.private,expected=entry['after_sha256'])
            must(control_handoff_values(actual)==control_handoff_values(expected)
                 and env_values(actual).get('R25_CORE_RELEASE_POLICY_SHA256')==env_values(expected).get('R25_CORE_RELEASE_POLICY_SHA256'),
                 'community_upgrade_runtime_handoff')
        else:
            permitted=set(entry.values()) if phase=='mixed' else {entry[phase+'_sha256']}
            must(sha(actual) in permitted,'community_upgrade_target_drift:'+name)
    after=community_upgrade_render(rt,plan,before,historical=historical)
    must(all(sha(after[n])==plan['files'][n]['after_sha256'] for n in after),'community_upgrade_render_binding')
    for name,raw in after.items():
        saved=folder/'after'/name
        if saved.exists():must(read(saved,rt.private)==raw,'community_upgrade_after_image')
        else:must(phase=='before','community_upgrade_after_image_missing')
    effective=applied_knowledge_publication(rt,proof_json(historical,rt.preserved()['policy'],rt.private),
                                          env_values(before['handoff']),historical=history)
    if not runtime:revision_stopped(rt);revision_apps_committed(rt)
    return effective,after


def prepare_community_supervision(rt, request, review):
    must(set(request)=={'schema','deploy','controller_deploy','community_deploy','review_evidence_sha256'}
         and request['schema']=='R25_COMMUNITY_SUPERVISION_REQUEST_V1','community_upgrade_request')
    must(sha(review)==digest(request['review_evidence_sha256']),'community_upgrade_review')
    with rt.lease():
        must(not (rt.store/'COMMUNITY_SUPERVISION_ACTIVE.json').exists(),'community_upgrade_already_installed')
        marker=json_read(rt.store/'KNOWLEDGE_PUBLICATION_ACTIVE.json',rt.private)
        legacy=community_upgrade_legacy(rt,before=True)
        _,community=knowledge_community_bundle(rt,request['community_deploy'],request['controller_deploy'])
        plan=dict(request,schema=COMMUNITY_UPGRADE_SCHEMA,legacy=legacy,lease=community_upgrade_lease(rt),
                  knowledge_approval_sha256=digest(marker['approval_sha256']),
                  community_cli_sha256=sha(community['community_host_cli.py']),
                  preserved={n:sha(read(p,rt.private)) for n,p in rt.preserved().items()})
        before={n:read(*rt.targets()[n]) for n in COMMUNITY_UPGRADE_TARGETS}
        after=community_upgrade_render(rt,plan,before)
        plan['files']={n:{'before_sha256':sha(before[n]),'after_sha256':sha(after[n])} for n in before}
        ident=sha(encoded(plan));folder=community_upgrade_folder(rt,ident)
        community_upgrade_verify(rt,plan,folder,'before')
        rt.mkdir(folder)
        for name,raw in [('UNSIGNED_PLAN.json',encoded(plan)),('review.json',review)]:
            p=folder/name
            if p.exists():must(read(p,rt.private)==raw,'community_upgrade_preparation_drift')
            else:rt.atomic(p,raw)
    return {'outcome':'COMMUNITY_SUPERVISION_PREPARED_NOT_INSTALLED','approval_sha256':ident,'folder':str(folder)}


def community_upgrade_load(rt, ident):
    folder=community_upgrade_folder(rt,ident)
    plan=json_read(folder/'approval.json',rt.private,ident)
    must(read(folder/'UNSIGNED_PLAN.json',rt.private,expected=ident)==encoded(plan),'community_upgrade_exact_approval')
    read(folder/'review.json',rt.private,expected=plan['review_evidence_sha256'])
    return plan,folder


def community_upgrade_state(rt, plan, ident):
    # Keep the same immutable service installation and append new run receipts.
    folder=rt.root/'runtime/community/installations'/plan['legacy']['plan_sha256']
    state=dict(schema='ARTLIVE_COMMUNITY_SUPERVISION_V2',plan_sha256=plan['legacy']['plan_sha256'],
               upgrade_sha256=ident,legacy_state_sha256=plan['legacy']['state_sha256'],
               desired='RUNNING',attempts=[],budget_start=0,unhealthy=None,stable=None,
               reason='REVIEWED_RECOVERY',resumptions=[])
    return folder/'supervision-v2.json',encoded(state)


def install_community_supervision(rt, ident, *, recover=False, fault=None):
    plan,folder=community_upgrade_load(rt,ident)
    journal_path=folder/'journal.json';marker=rt.store/'COMMUNITY_SUPERVISION_ACTIVE.json'
    receipt={'schema':COMMUNITY_UPGRADE_SCHEMA,'approval_sha256':ident,'phase':'INSTALLED'}
    if journal_path.exists():
        record=json_read(journal_path,rt.private)
        must(record.get('schema')==COMMUNITY_UPGRADE_SCHEMA and record.get('approval_sha256')==ident,
             'community_upgrade_journal_identity')
        if record['phase']=='INSTALLED':
            applied_community_supervision(rt,json_read(rt.preserved()['policy'],rt.private),
                env_values(read(rt.targets()['handoff'][0],rt.private)))
            rt.supervise('start')
            return {'outcome':'COMMUNITY_SUPERVISION_INSTALLED_VERIFIED','approval_sha256':ident}
        must(recover and record['phase']=='INSTALL_INTENT','community_upgrade_explicit_recovery_required')
    else:
        must(not recover,'community_upgrade_not_started')
        must(not marker.exists(),'community_upgrade_foreign_marker')
        community_upgrade_verify(rt,plan,folder,'before')
    safe=False
    try:
        if recover:rt.require_watchdog_stopped()
        else:rt.supervise('stop')
        with rt.lease():
            rt.require_watchdog_stopped()
            _,after=community_upgrade_verify(rt,plan,folder,'mixed' if recover else 'before')
            for side in ('before','after'):rt.mkdir(folder/side)
            for name in COMMUNITY_UPGRADE_TARGETS:
                for side in ('before','after'):
                    p=folder/side/name
                    raw=after[name] if side=='after' else read(*rt.targets()[name])
                    if p.exists():read(p,rt.private,expected=plan['files'][name][side+'_sha256'])
                    else:rt.atomic(p,raw)
            state_path,state_raw=community_upgrade_state(rt,plan,ident)
            if state_path.exists():must(read(state_path,rt.private)==state_raw,'community_upgrade_state_already_consumed')
            else:rt.atomic(state_path,state_raw)
            rt.write_state(journal_path,dict(receipt,phase='INSTALL_INTENT'))
            for name in COMMUNITY_UPGRADE_TARGETS:
                path,owner,mode=rt.targets()[name];entry=plan['files'][name]
                current=sha(read(path,owner,mode))
                if current!=entry['after_sha256']:
                    must(current==entry['before_sha256'],'community_upgrade_install_drift')
                    rt.atomic(path,after[name],before=current,owner=owner,mode=mode)
                if fault:fault(name)
            community_upgrade_verify(rt,plan,folder,'after')
            value={'schema':COMMUNITY_UPGRADE_SCHEMA,'approval_sha256':ident}
            if marker.exists():must(json_read(marker,rt.private)==value,'community_upgrade_foreign_marker')
            else:rt.atomic(marker,encoded(value))
            rt.write_state(journal_path,receipt)
            applied_community_supervision(rt,json_read(rt.preserved()['policy'],rt.private),
                env_values(read(rt.targets()['handoff'][0],rt.private)))
            safe=True
    finally:
        if not safe:
            # A failure before replacing any control file can resume the old
            # watchdog. Mixed bytes stay stopped for explicit forward recovery.
            try:
                with rt.lease():
                    must(not marker.exists(),'community_upgrade_marker_present')
                    community_upgrade_verify(rt,plan,folder,'before')
                    safe=True
            except Exception:
                pass
        if safe:rt.supervise('start')
    return {'outcome':'COMMUNITY_SUPERVISION_INSTALLED','approval_sha256':ident}


def applied_community_supervision(rt, value, handoff, *, historical=None):
    marker=json_read(rt.store/'COMMUNITY_SUPERVISION_ACTIVE.json',rt.private)
    ident=digest(marker.get('approval_sha256'))
    must(marker=={'schema':COMMUNITY_UPGRADE_SCHEMA,'approval_sha256':ident},'community_upgrade_active_pointer')
    plan,folder=community_upgrade_load(rt,ident)
    must(json_read(folder/'journal.json',rt.private)=={'schema':COMMUNITY_UPGRADE_SCHEMA,
         'approval_sha256':ident,'phase':'INSTALLED'},'community_upgrade_not_committed')
    effective,_=community_upgrade_verify(rt,plan,folder,'after',runtime=True,historical=historical)
    must(value==proof_json(historical,rt.preserved()['policy'],rt.private)
         and handoff==env_values(proof_read(historical,rt.targets()['handoff'][0],rt.private)),'community_upgrade_arguments')
    state_path,_=community_upgrade_state(rt,plan,ident)
    state=json_read(state_path,rt.private)
    must(state.get('schema')=='ARTLIVE_COMMUNITY_SUPERVISION_V2'
         and state.get('upgrade_sha256')==ident and state.get('plan_sha256')==plan['legacy']['plan_sha256']
         and state.get('legacy_state_sha256')==plan['legacy']['state_sha256'],'community_upgrade_state_binding')
    effective['controllers']['lifecycle_adapter.py']=plan['files']['lifecycle']['after_sha256']
    return effective


def visibility_sql(manifest, pre, *, restore=False):
    """One transaction; only current selection rows. Never an import rollback."""
    def lit(x): return "'"+x.replace("'","''")+"'"
    def obj(x): return lit(json.dumps(x,separators=(',',':'),ensure_ascii=False))+'::jsonb'
    def fp(table):
        must(re.fullmatch('[a-z_][a-z_0-9]*',table),'visibility_table_name')
        return "(SELECT jsonb_build_object('rows',count(*),'md5',md5(coalesce(string_agg(to_jsonb(t)::text,E'\\n' ORDER BY to_jsonb(t)::text),''))) FROM public.\""+table+'\" t)'
    def fingerprints(tables):
        pairs=[lit(t)+','+fp(t) for t in sorted(tables)]
        return ' || '.join('jsonb_build_object('+','.join(pairs[i:i+20])+')' for i in range(0,len(pairs),20))
    def check(condition,reason): return 'IF NOT ('+condition+') THEN RAISE EXCEPTION '+lit(reason)+'; END IF;\n'
    heads=sorted(manifest['heads'],key=lambda x:x['batch_id'])
    must(len(heads)==12 and len(manifest['rows'])==486,'visibility_sql_scope')
    for h in heads:must(re.fullmatch('[a-f0-9-]{36}',h['batch_id']) and h['revision']==1,'visibility_head_identity')
    bids=','.join(lit(h['batch_id'])+'::uuid' for h in heads)
    expr="(SELECT coalesce(jsonb_agg(to_jsonb(t) ORDER BY batch_id),'[]'::jsonb) FROM catalog_batch_current_revisions t WHERE batch_id IN ("+bids+'))'
    retained={k:v for k,v in pre.items() if k!='catalog_batch_current_revisions'}
    must(len(retained)>10 and all(t in retained for t in ('catalog_paintings','catalog_source_records')),'visibility_complete_preimage')
    body='\n'.join('PERFORM pg_advisory_xact_lock(hashtextextended('+lit('catalog-import:'+h['batch_id']+':1')+',0));' for h in heads)+'\n'
    body+=check(expr+' = '+obj([] if restore else heads),'VISIBILITY_SELECTION_PREIMAGE_DRIFT')
    body+=check('(SELECT jsonb_agg(public_id::text ORDER BY public_id::text) FROM catalog_paintings WHERE current_batch_id IN ('+bids+')) = '+obj(sorted(x['painting_id'] for x in manifest['rows'])),'VISIBILITY_UUID_DRIFT')
    body+=check('(SELECT count(*) FROM catalog_source_records WHERE batch_id IN ('+bids+')) = 486','VISIBILITY_SOURCE_COUNT')
    if not restore:body+=check('('+fingerprints(retained)+') = '+obj(retained),'VISIBILITY_RETAINED_DRIFT')
    body+='before_retained := '+fingerprints(retained)+';\n'
    if restore:body+='INSERT INTO catalog_batch_current_revisions(batch_id,revision,selected_at) SELECT batch_id,revision,selected_at FROM jsonb_populate_recordset(NULL::catalog_batch_current_revisions,'+obj(heads)+');\n'
    else:body+='DELETE FROM catalog_batch_current_revisions WHERE batch_id IN ('+bids+');\n'
    body+='GET DIAGNOSTICS changed = ROW_COUNT;\n'+check('changed = 12','VISIBILITY_ROW_COUNT')
    body+=check(expr+' = '+obj(heads if restore else []),'VISIBILITY_POSTIMAGE')
    body+=check('('+fingerprints(retained)+') = before_retained','VISIBILITY_UNRELATED_WRITE')
    return ("\\set ON_ERROR_STOP on\nBEGIN ISOLATION LEVEL REPEATABLE READ;\nSET LOCAL lock_timeout='5000ms'; SET LOCAL statement_timeout='45000ms';\nLOCK TABLE catalog_batch_current_revisions IN SHARE ROW EXCLUSIVE MODE;\nDO $visibility$ DECLARE changed integer; before_retained jsonb; BEGIN\n"+body+"END $visibility$;\nCOMMIT;\n").encode()


def visibility_phase(rt, folder, ident, phase):
    path=folder/'journal.json'
    old=json_read(path,rt.private) if path.exists() else {'history':[]}
    rt.write_state(path,dict(schema=VISIBILITY_SCHEMA,approval_sha256=ident,phase=phase,
                            history=old['history']+[phase]))


def visibility_execute(rt, ident, *, database, guard, supervise, recover=False, restore=False, fault=None):
    """Bound coordinator API. Callbacks are private host adapters, never CLI SQL.

    database('observe') returns exact before/after or refuses partial/foreign
    state; database('delist'/'restore') submits the plan-bound SQL ONCE. A lost
    receipt is reconciled by observe; SQL_INTENT is never automatically replayed.
    guard calls the installed original require_backend_eligible with this lease.
    supervise uses the original owned-watchdog controls. No service restarts.
    """
    folder=visibility_folder(rt,ident);plan=json_read(folder/'approval.json',rt.private,ident)
    with rt.lease():
        # Verify the real original lease even in mixed recovery; this must NOT
        # call policy()/eligibility until the two controls form a complete pair.
        guard('lease',rt.fd)
        journal=folder/'journal.json'
        old=json_read(journal,rt.private) if journal.exists() else None
        phase=old['phase'] if old else None
        if phase in ('COMMITTED','RESTORED') and not restore:
            visibility_proof(rt,plan,folder,phase='before' if phase=='RESTORED' else 'after')
            must(database('observe')==('after' if phase=='COMMITTED' else 'before'),'visibility_terminal_data_drift')
            guard('eligible',rt.fd);supervise('status',rt.fd)
            return phase+'_VERIFIED_NOOP'
        must(recover == bool(old) or (restore and phase=='COMMITTED'),'visibility_recover_original_transaction')
        visibility_proof(rt,plan,folder,phase='mixed' if old else 'before')
        active=rt.store/'CATALOG_VISIBILITY_ACTIVE.json'
        if active.exists():must(json_read(active,rt.private)=={'schema':VISIBILITY_MARKER,'approval_sha256':ident},'visibility_foreign_active')
        revision_stopped(rt)
        observed=database('observe')
        must(observed in ('before','after'),'visibility_unknown_database_state')
        must(old is not None or observed=='before','visibility_fresh_preimage')
        if recover:
            # The original stop-metadata loader validates Core policy. It must
            # not be invoked against mixed controls or SQL_INTENT. An interrupted
            # installer already stopped its owned watchdog before any mutation.
            try:rt.require_watchdog_stopped()
            except Refused as error:
                must(str(error)=='watchdog_must_be_stopped_before_mixed_recovery' and
                     phase in ('DELIST_VERIFY_INTENT','RESTORED_VERIFY_INTENT'),
                     'visibility_recovery_requires_stopped_or_verified_receipt')
                outcome='COMMITTED' if phase=='DELIST_VERIFY_INTENT' else 'RESTORED'
                must(observed==('after' if outcome=='COMMITTED' else 'before'),
                     'visibility_watchdog_receipt_data')
                visibility_proof(rt,plan,folder,phase='after' if outcome=='COMMITTED' else 'before')
                guard('eligible',rt.fd);supervise('status',rt.fd)
                visibility_phase(rt,folder,ident,outcome)
                return outcome
        else:
            supervise('stop',rt.fd)
            rt.require_watchdog_stopped()
        if not old:visibility_phase(rt,folder,ident,'INSTALL_INTENT')
        for name,(path,owner,mode) in visibility_paths(rt).items():
            item=plan['files'][name];live=sha(read(path,owner,mode))
            if live==item['before_sha256']:
                rt.atomic(path,read(folder/'after'/name,rt.private,expected=item['after_sha256']),before=live,owner=owner,mode=mode)
            if fault:fault('after:'+name)
        marker=rt.store/'CATALOG_VISIBILITY_ACTIVE.json'
        want={'schema':VISIBILITY_MARKER,'approval_sha256':ident}
        if marker.exists():must(json_read(marker,rt.private)==want,'visibility_foreign_active')
        else:rt.atomic(marker,encoded(want))
        if fault:fault('after:marker')
        if restore:
            must(phase in ('COMMITTED','RESTORE_INTENT') or recover,'visibility_restore_state')
            if observed=='after':
                must(phase!='RESTORE_INTENT','visibility_uncertain_restore_no_replay')
                visibility_phase(rt,folder,ident,'RESTORE_INTENT')
                database('restore')
                if fault:fault('after:restore-sql')
                must(database('observe')=='before','visibility_restore_unknown')
            visibility_phase(rt,folder,ident,'RESTORED_VERIFY_INTENT')
            outcome='RESTORED'
        elif recover and observed=='before' and phase in ('SQL_INTENT','RESTORE_INTENT','RESTORED_VERIFY_INTENT'):
            # Receipt absent, readback unchanged: retire this approval. Never
            # resubmit it, refund it or guess whether the remote child stopped.
            visibility_phase(rt,folder,ident,'RESTORED_VERIFY_INTENT');outcome='RESTORED'
        elif observed=='after':
            must(old is not None and phase in ('SQL_INTENT','DELIST_VERIFY_INTENT','COMMITTED'),
                 'visibility_unattributed_postimage')
            visibility_phase(rt,folder,ident,'DELIST_VERIFY_INTENT');outcome='COMMITTED'
        else:
            visibility_phase(rt,folder,ident,'CONTROLS_READY');guard('eligible',rt.fd)
            visibility_phase(rt,folder,ident,'SQL_INTENT')
            if fault:fault('before:sql')
            database('delist')
            if fault:fault('after:sql')
            must(database('observe')=='after','visibility_sql_unknown')
            visibility_phase(rt,folder,ident,'DELIST_VERIFY_INTENT');outcome='COMMITTED'
        visibility_proof(rt,plan,folder)
        guard('eligible',rt.fd)
        if outcome=='RESTORED':
            for name,(path,owner,mode) in reversed(list(visibility_paths(rt).items())):
                entry=plan['files'][name]
                rt.atomic(path,read(folder/'before'/name,rt.private,expected=entry['before_sha256']),
                          before=entry['after_sha256'],owner=owner,mode=mode)
                if fault:fault('restore:'+name)
            guard('eligible',rt.fd)
        if fault:fault('before:watchdog')
        start_intent=folder/(outcome+'-watchdog-start-intent.json')
        if start_intent.exists():
            # A missing PID/exit receipt after durable start intent is UNKNOWN,
            # not permission for another fork. Only owned status can reconcile.
            json_read(start_intent,rt.private)
            supervise('status',rt.fd)
        else:
            rt.atomic(start_intent,encoded(dict(schema=VISIBILITY_SCHEMA,approval_sha256=ident,
                                               operation=outcome,automatic_retries=0)))
            if fault:fault('after:watchdog-intent')
            supervise('start',rt.fd)
        supervise('status',rt.fd)
        if fault:fault('after:watchdog')
        visibility_phase(rt,folder,ident,outcome)
        return outcome


def prepare_catalog_visibility(rt, request, *, manifest_raw, preimages_raw, review_raw):
    """Prepare only; approval.json must arrive via the existing human channel."""
    must(set(request)=={'schema','deploy','controller_deploy','review_sha256','host'} and
         request['schema']=='R25_CATALOG_VISIBILITY_REQUEST_V1','visibility_request_fields')
    must(sha(review_raw)==request['review_sha256'] and bool(json.loads(review_raw)), 'visibility_review_identity')
    manifest=visibility_manifest(manifest_raw);pre=json.loads(preimages_raw)
    must(pre.get('catalog_batch_current_revisions')==VISIBILITY_HEADS['before'], 'visibility_preimage')
    with rt.lease():
        revision_stopped(rt);revision_apps_committed(rt)
        marker=rt.store/'CATALOG_VISIBILITY_ACTIVE.json'
        must(not marker.exists() and not marker.is_symlink(),'visibility_already_consumed')
        policy=json_read(rt.preserved()['policy'],rt.private,VISIBILITY_POLICY)
        hand=read(rt.targets()['handoff'][0],rt.private)
        applied_publication_repair(rt,policy,env_values(hand))
        parent=json_read(rt.store/'CORE_PUBLICATION_REPAIR_ACTIVE.json',rt.private)
        must(parent=={'schema':PUBLICATION_REPAIR_MARKER,'approval_sha256':VISIBILITY_PARENT},'visibility_supported_parent')
        _,sources=revision_bundles(rt,request['deploy'],request['controller_deploy'])
        before={k:read(path,owner,mode) for k,(path,owner,mode) in visibility_paths(rt).items()}
        after={'vmm_controller.py':sources['vmm_controller.py'],
               'handoff':visibility_handoff(hand,sha(sources['vmm_controller.py']))}
        compat=policy['upgrade']['compatibility']
        old=json_read(Path(compat['retention_manifest_path']),rt.private,VISIBILITY_RETENTION)
        retention=encoded(visibility_retention(old))
        dest=rt.store/'catalog-visibility-retention'/(sha(retention)+'.json')
        preserved={}
        for name in ('policy','core-current','original-controller-active'):
            path=rt.preserved()[name]
            preserved[str(path)]={'sha256':sha(read(path,rt.private)),'owner':list(rt.private),'mode':0o600}
        for rel,owner,mode in [('operations/core_release_guard.py',rt.scripts,0o700),
                              ('operations/lifecycle_adapter.py',rt.scripts,0o700),
                              ('operations/r25-publisher/core_business.py',rt.private,0o600)]:
            path=rt.root/rel;preserved[str(path)]={'sha256':sha(read(path,owner,mode)),'owner':list(owner),'mode':mode}
        plan=dict(schema=VISIBILITY_SCHEMA,deploy=request['deploy'],controller_deploy=request['controller_deploy'],
            review_sha256=request['review_sha256'],manifest_sha256=VISIBILITY_MANIFEST,policy_sha256=VISIBILITY_POLICY,
            parent=VISIBILITY_PARENT,current=json_read(rt.preserved()['core-current'],rt.private),preserved=preserved,
            files={k:{'before_sha256':sha(before[k]),'after_sha256':sha(after[k])} for k in before},
            retention_before={'path':compat['retention_manifest_path'],'sha256':VISIBILITY_RETENTION},
            retention_after={'path':str(dest),'sha256':sha(retention)},preimages_sha256=sha(preimages_raw),
            sql_sha256=sha(visibility_sql(manifest,pre)),restore_sql_sha256=sha(visibility_sql(manifest,pre,restore=True)),
            private_owner=list(rt.private),host=request['host'])
        ident=sha(encoded(plan));folder=visibility_folder(rt,ident)
        must(not folder.exists(),'visibility_prepared_identity_exists_reconcile')
        for path in (folder,folder/'before',folder/'after',dest.parent):rt.mkdir(path)
        if dest.exists():read(dest,rt.private,expected=sha(retention))
        else:rt.atomic(dest,retention)
        materials={'UNSIGNED_PLAN.json':encoded(plan),'manifest.json':manifest_raw,'preimages.json':preimages_raw,
                   'review.json':review_raw,'delist.sql':visibility_sql(manifest,pre),
                   'restore.sql':visibility_sql(manifest,pre,restore=True),
                   **{'before/'+k:v for k,v in before.items()},**{'after/'+k:v for k,v in after.items()}}
        for name,raw in materials.items():rt.atomic(folder/name,raw)
        visibility_proof(rt,plan,folder,phase='before')
        return dict(outcome='VISIBILITY_PREPARED_UNSIGNED_NOT_AUTHORIZED',plan_sha256=ident,plan_path=str(folder/'UNSIGNED_PLAN.json'))


class VisibilityHost:
    """Production adapter: original guard, original lifecycle, one bounded SQL.

    The interpreter and this module come from the reviewed private bundle. No
    callback, SQL, executable, credential or database name is accepted from CLI.
    """
    TARGET = ROOT/'runtime/catalog-ingestion/huaniao-72977ec5c3af/work/production-target.json'
    GUARD_SHA = '64ee9378d03b7d46c37ce9dfd8ee8f5a0a7bdeb2bdd589ccde4fe02ecf1fe8ff'
    LIFECYCLE_SHA = '94e7413c31668d56ecec774f6497cc8a31d2135346d7c91d1990e27f77b471a8'

    def __init__(self, rt, plan, folder):
        import types,sys,pwd
        must(rt.root==ROOT and rt.lock==LOCK and os.geteuid()==0,'visibility_production_host')
        self.rt,self.plan,self.folder=rt,plan,folder
        self.guard_module=types.ModuleType('core_release_guard');self.guard_module.__file__=str(ROOT/'operations/core_release_guard.py')
        sys.modules['core_release_guard']=self.guard_module
        exec(compile(read(Path(self.guard_module.__file__),rt.scripts,0o700,self.GUARD_SHA),self.guard_module.__file__,'exec',dont_inherit=True),self.guard_module.__dict__)
        must(set(plan['host'])=={'target','psql','pgpass_file','python','lock'},'visibility_host_fields')
        self.account=pwd.getpwnam('artlivepg25')
        must((self.account.pw_uid,self.account.pw_gid)==(999,999),'visibility_database_os_account')
        self.cfg=json.loads(read(self.TARGET,tuple(plan['host']['target']['owner']),plan['host']['target']['mode'],plan['host']['target']['sha256']))
        must(self.cfg['database']=='artlive_r25_production' and self.cfg['database_user']=='artlive_r25_app' and
             self.cfg['port']==55640 and self.cfg['psql']=='/root/autodl-tmp/artlive-r25-native-pg16/pgsql-16.15/bin/psql' and
             self.cfg['pgpass_file']==str(ROOT/'runtime/postgres/app.pgpass'),'visibility_database_target')
        for key in ('psql','pgpass_file'):
            item=plan['host'][key]
            read(Path(self.cfg[key]),tuple(item['owner']),item['mode'],item['sha256'])
        self.backend=plan['current']['release']['artifact_sha256']

    def guard(self, mode, fd):
        observed=self.rt.lock.stat();wanted=self.plan['host']['lock']
        must(wanted=={'device':observed.st_dev,'inode':observed.st_ino,'uid':observed.st_uid,'gid':observed.st_gid,'mode':stat.S_IMODE(observed.st_mode)},'visibility_original_lock_identity')
        verifier=self.guard_module.BusinessGuard()
        verifier.verify_lease(fd)  # exact retained inode/verifier, even in recovery
        if mode=='eligible':return verifier.require_backend_eligible(self.backend,fd)
        must(mode=='lease','visibility_guard_mode')

    def pg(self, sql, *, write=False):
        import subprocess
        must(self.rt.fd is not None,'visibility_lease_required')
        self.guard('lease',self.rt.fd)
        c=self.cfg
        # Executable and credential identities are rechecked immediately before
        # every call. stderr remains private; public errors contain no SQL/secret.
        for key in ('psql','pgpass_file'):
            item=self.plan['host'][key];read(Path(c[key]),tuple(item['owner']),item['mode'],item['sha256'])
        env=dict(PATH='/usr/bin:/bin',LANG='C.UTF-8',LC_ALL='C.UTF-8',PGPASSFILE=c['pgpass_file'],PGCONNECT_TIMEOUT='5',
                 PGAPPNAME='artlive_visibility_'+sha(encoded(self.plan))[:20],
                 PGOPTIONS='-c default_transaction_read_only='+('off' if write else 'on')+' -c statement_timeout=45000 -c lock_timeout=5000')
        if c.get('pg_library_path'):env['LD_LIBRARY_PATH']=c['pg_library_path']
        argv=[c['psql'],'-X','-qAt','-v','ON_ERROR_STOP=1','-w','-h','127.0.0.1','-p','55640','-U',c['database_user'],'-d',c['database']]
        return subprocess.run(argv,input=sql,capture_output=True,env=env,user=999,group=999,
             extra_groups=os.getgrouplist(self.account.pw_name,999),pass_fds=(self.rt.fd,),timeout=60)

    def database(self, mode):
        if mode in ('delist','restore'):
            # O_EXCL intent plus the coordinator's SQL_INTENT forbids resending
            # after timeout, receipt loss, nonzero exit, or another invocation.
            sql=read(self.folder/('delist.sql' if mode=='delist' else 'restore.sql'),self.rt.private,
                     expected=self.plan['sql_sha256' if mode=='delist' else 'restore_sql_sha256'])
            intent=self.folder/(mode+'-intent.json')
            self.rt.atomic(intent,encoded(dict(sql_sha256=sha(sql),automatic_retries=0)))
            try:
                p=self.pg(sql,write=True)
                self.rt.atomic(self.folder/(mode+'.stdout'),p.stdout)
                self.rt.atomic(self.folder/(mode+'.stderr'),p.stderr)
                self.rt.atomic(self.folder/(mode+'-exit.json'),encoded(dict(exit_status=p.returncode)))
            except Exception as error:
                self.rt.atomic(self.folder/(mode+'-unknown.json'),encoded(dict(error_type=type(error).__name__,automatic_retries=0)))
                raise Refused('visibility_sql_receipt_unknown_reconcile_no_replay') from error
            must(p.returncode==0,'visibility_sql_nonzero_reconcile_no_replay')
            return
        must(mode=='observe','visibility_database_mode')
        manifest=visibility_manifest(read(self.folder/'manifest.json',self.rt.private,expected=VISIBILITY_MANIFEST))
        ids=','.join("'"+h['batch_id']+"'::uuid" for h in manifest['heads'])
        # Observe head state and all original retained tables in a single MVCC
        # snapshot; no writes or adoption of an unbound/partial catalogue.
        b=self.guard_module.business_module(json_read(self.rt.preserved()['policy'],self.rt.private,VISIBILITY_POLICY))
        sql=b.RETENTION_SQL.replace("SET LOCAL statement_timeout='8000ms';", "SET LOCAL statement_timeout='45000ms';")
        sql=sql.replace("'active_work',", "'visibility_heads',(SELECT coalesce(jsonb_agg(to_jsonb(t) ORDER BY batch_id),'[]'::jsonb) FROM catalog_batch_current_revisions t WHERE batch_id IN ("+ids+")),'visibility_sql_children',(SELECT count(*) FROM pg_stat_activity WHERE application_name='artlive_visibility_"+sha(encoded(self.plan))[:20]+"' AND pid<>pg_backend_pid()),'active_work',")
        p=self.pg(sql.encode());must(p.returncode==0,'visibility_observation_unknown')
        current=json.loads(p.stdout)
        heads=current.pop('visibility_heads');must(current.pop('visibility_sql_children')==0,'visibility_sql_child_still_running')
        must(current['active_work']==0,'visibility_work_in_flight')
        old=json_read(Path(self.plan['retention_before']['path']),self.rt.private,VISIBILITY_RETENTION)
        other={k:x for k,x in current['tables'].items() if k!='catalog_batch_current_revisions'}
        must(other=={k:x for k,x in old['tables'].items() if k!='catalog_batch_current_revisions'},'visibility_unrelated_catalog_drift')
        for side,want in [('before',sorted(manifest['heads'],key=lambda h:h['batch_id'])),('after',[])]:
            if heads==want and current['tables']['catalog_batch_current_revisions']==VISIBILITY_HEADS[side]:return side
        raise Refused('visibility_partial_or_foreign_data')

    def supervise(self, mode, fd):
        import subprocess
        self.guard('lease',fd)
        entry=ROOT/'operations/lifecycle_adapter.py'
        read(entry,self.rt.scripts,0o700,self.LIFECYCLE_SHA)
        # Use the installed lifecycle entry with its inherited original lease.
        # Do not call an app stop/recover or start another supervisor.
        hand=env_values(read(ROOT/'runtime/handoff-control.env',self.rt.private))
        python=Path(hand['R25_PYTHON']);must(python.is_absolute(),'visibility_original_python')
        item=self.plan['host']['python'];self.guard_module.read_file(python.resolve(),owner=tuple(item['owner']),mode=item['mode'],expected=item['sha256'],limit=64*1024*1024)
        env={'PATH':'/usr/bin:/bin','LANG':'C.UTF-8','R25_ROOT':str(ROOT),
             'ARTLIVE_R25_HANDOFF_CONFIG':str(ROOT/'runtime/handoff-control.env'),'R25_DEPLOYMENT_LEASE_FD':'42'}
        command={'stop':'supervisor-stop','start':'supervisor-start','status':'supervisor-status'}[mode]
        if fd!=42:
            try:os.fstat(42)
            except OSError:pass
            else:raise Refused('visibility_inherited_fd_42_already_owned')
            os.dup2(fd,42,inheritable=False)
        try:
            p=subprocess.run([str(python),'-B',str(entry),command],env=env,stdin=subprocess.DEVNULL,
                             capture_output=True,pass_fds=(42,),timeout=90)
        finally:
            if fd!=42:os.close(42)
        evidence=self.folder/('watchdog-'+mode+'-'+os.urandom(8).hex()+'.json')
        self.rt.atomic(evidence,encoded(dict(exit_status=p.returncode,stdout=p.stdout.decode(errors='replace'),stderr=p.stderr.decode(errors='replace'))))
        must(p.returncode==0,'visibility_original_watchdog_'+mode+'_refused')


CODE_CONTROLLER_SCHEMA='R25_COMMUNITY_CODE_CONTROLLER_V1'
CODE_CONTROLLER_TARGETS=('vmm_controller.py','lifecycle','handoff')


def code_controller_folder(rt,ident):
    return rt.store/'community-code-publication'/digest(ident)


def code_core_receipt(rt, historical=None):
    raw=proof_read(historical,rt.preserved()['core-current'],rt.private);current=json_bytes(raw)
    tx=digest(current['transaction_id'],32)
    journal=read(rt.root/'runtime/core-publications/transactions'/tx/'journal.json',rt.private)
    receipt=json_bytes(journal)
    must(receipt['phase']=='COMMITTED' and receipt['transaction_id']==tx and
         receipt['candidate']==current['release'],'community_code_core_not_committed')
    return raw,journal,current['release']


def code_core_runtime(rt, *, historical=None, read_archived_jar=None):
    raw,journal,release=code_core_receipt(rt,historical)
    must((historical is None)==(read_archived_jar is None),'community_code_history_requires_verified_archive')
    jar=rt.root/'release/artifacts/backend.jar'
    directory_fd=None;fd=None
    try:
        flags=os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC
        directory_fd=os.open('/',flags)
        for part in jar.parts[1:-1]:
            next_fd=os.open(part,flags,dir_fd=directory_fd)
            os.close(directory_fd);directory_fd=next_fd
        parent=os.fstat(directory_fd)
        must(stat.S_ISDIR(parent.st_mode) and
             (parent.st_uid,parent.st_gid,stat.S_IMODE(parent.st_mode))==(*rt.scripts,0o700),
             'community_code_runtime_jar_directory_identity')
        directory_identity={'device':parent.st_dev,'inode':parent.st_ino,
                            'uid':parent.st_uid,'gid':parent.st_gid,'mode':0o700}
        if read_archived_jar is not None:
            actual=digest(release['artifact_sha256'])
            commit=digest(release['commit_sha'],40)
            folder=rt.root/'runtime/core-publications/releases'/(actual+'-'+commit)
            accepted=json_read(folder/'record.json',rt.private,digest(release['accepted_record_sha256']))
            must(accepted.get('commit_sha')==commit and accepted.get('artifact_sha256')==actual,
                 'community_code_archived_core_record')
            read_archived_jar(folder/'backend.jar',owner=rt.private,expected=actual,limit=256*1024*1024)
            return {'current_sha256':sha(raw),'transaction_sha256':sha(journal),'jar_sha256':actual,
                    'jar_directory':directory_identity}
        fd=os.open(jar.name,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK,dir_fd=directory_fd)
        before=os.fstat(fd)
        must(stat.S_ISREG(before.st_mode) and before.st_nlink==1 and
             (before.st_uid,before.st_gid,stat.S_IMODE(before.st_mode))==(*rt.private,0o600) and
             0<before.st_size<=256*1024*1024,'community_code_runtime_jar_identity')
        digestor=hashlib.sha256();size=0
        while True:
            block=os.read(fd,1024*1024)
            if not block:break
            size+=len(block);must(size<=before.st_size,'community_code_runtime_jar_grew')
            digestor.update(block)
        after=os.fstat(fd);named=os.stat(jar.name,dir_fd=directory_fd,follow_symlinks=False)
        fields=lambda s:(s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns,
                         s.st_uid,s.st_gid,s.st_mode,s.st_nlink)
        must(size==before.st_size and fields(before)==fields(after)==fields(named),
             'community_code_runtime_jar_raced')
        actual=digestor.hexdigest()
    finally:
        if fd is not None:os.close(fd)
        if directory_fd is not None:os.close(directory_fd)
    must(actual==release['artifact_sha256'],'community_code_runtime_jar_changed')
    return {'current_sha256':sha(raw),'transaction_sha256':sha(journal),'jar_sha256':actual,
            'jar_directory':directory_identity}


def code_controller_sources(rt,plan,*,historical=None):
    formal,sources=revision_bundles(rt,plan['deploy'],plan['controller_deploy'])
    _,community=knowledge_community_bundle(rt,plan['community_deploy'],plan['controller_deploy'])
    for name in MODULES:
        if name!='vmm_controller.py':
            path,owner,mode=rt.targets()['publisher-guard' if name=='core_release_guard.py' else name]
            must(proof_read(historical,path,owner,mode)==sources[name],'community_code_unrelated_module')
    parent=json_read(rt.root/'runtime/core-publications/controller-upgrades'/plan['reference_sha256']/'approval.json',
                     rt.private,plan['reference_sha256'])
    _,old=knowledge_community_bundle(rt,parent['vmm']['community']['deploy'],parent['deploy'])
    for name in COMMUNITY_FILES-{'community_host.py','community_host_cli.py'}:
        must(community[name]==old[name],'community_code_unrelated_community_module')
    must(plan['community_cli_sha256']==sha(community['community_host_cli.py']),'community_code_cli_binding')
    renderer_path=rt.root/'operations/r25-controller-candidates'/plan['controller_deploy']['commit']/'control_overlay.py'
    manifest=json_read(renderer_path.parent/'r25-controller-manifest.json',rt.private,plan['controller_deploy']['manifest_sha256'])
    expected=next(i['sha256'] for i in manifest['files'] if i['path']=='control_overlay.py')
    raw=read(renderer_path,rt.private,expected=expected)
    renderer=importlib.util.module_from_spec(importlib.util.spec_from_file_location('_community_code_renderer',renderer_path))
    sys.modules[renderer.__name__]=renderer
    exec(compile(raw,str(renderer_path),'exec',dont_inherit=True),renderer.__dict__)
    return formal,sources,renderer


def code_controller_render(rt,plan,before,*,historical=None):
    _,sources,renderer=code_controller_sources(rt,plan,historical=historical)
    after={'vmm_controller.py':sources['vmm_controller.py'],
           'lifecycle':renderer.render_community_code_lifecycle(before['lifecycle'])}
    handoff=before['handoff'];values=env_values(handoff)
    for key,name in [('R25_VMM_CONTROLLER_SHA256','vmm_controller.py'),('R25_LIFECYCLE_ADAPTER_SHA256','lifecycle')]:
        old=(key+'='+values[key]+'\n').encode()
        must(handoff.count(old)==1,'community_code_handoff_line')
        handoff=handoff.replace(old,(key+'='+sha(after[name])+'\n').encode())
    after['handoff']=handoff
    return after


def verify_code_controller(rt,plan,folder,phase,*,runtime=False,historical=None,read_archived_jar=None):
    must(set(plan)=={'schema','deploy','controller_deploy','community_deploy','community_cli_sha256',
         'community_source_provenance','reference_sha256','core_runtime','review_evidence_sha256',
         'lease','preserved','files'} and plan['schema']==CODE_CONTROLLER_SCHEMA and
         phase in ('before','mixed','after'),'community_code_controller_plan')
    must(plan['lease']==community_upgrade_lease(rt),'community_code_lease_changed')
    must(historical is None or (runtime and phase=='after'),'community_code_history_runtime_only')
    parent=digest(plan['reference_sha256'])
    must(json_read(rt.store/'REFERENCE_PUBLICATION_ACTIVE.json',rt.private)==
         {'schema':REFERENCE_MARKER,'approval_sha256':parent},'community_code_reference_changed')
    receipt=json_read(rt.root/'runtime/core-publications/controller-upgrades'/parent/'journal.json',rt.private)
    must(receipt['phase']=='INSTALLED' and receipt['approval_sha256']==parent,'community_code_reference_incomplete')
    observed=code_core_runtime(rt,historical=historical,read_archived_jar=read_archived_jar)
    must(observed==plan['core_runtime'],'community_code_core_runtime_changed')
    source=plan['community_source_provenance']
    must(set(source)=={'commit','run_id','run_attempt','archive_sha256','manifest_sha256'},'community_code_source_fields')
    digest(source['commit'],40);digest(source['archive_sha256']);digest(source['manifest_sha256'])
    for key in ('run_id','run_attempt'):
        must(type(source[key]) is str and re.fullmatch('[1-9][0-9]{0,19}',source[key]),'community_code_source_run')
    must(set(plan['preserved'])==set(rt.preserved()),'community_code_preserved_inventory')
    for name,path in rt.preserved().items():
        if runtime and name not in {'policy','core-current','original-controller-active','application'}:continue
        proof_read(historical,path,rt.private,expected=plan['preserved'][name])
    must(set(plan['files'])==set(CODE_CONTROLLER_TARGETS),'community_code_fixed_targets')
    before={};history=dict(historical or {})
    for name in CODE_CONTROLLER_TARGETS:
        entry=plan['files'][name]
        must(set(entry)=={'before_sha256','after_sha256'},'community_code_target_fields')
        for wanted in entry.values():digest(wanted)
        path,owner,mode=rt.targets()[name];saved=folder/'before'/name
        if saved.exists():before[name]=read(saved,rt.private,expected=entry['before_sha256'])
        else:
            must(phase=='before','community_code_missing_preimage')
            before[name]=read(path,owner,mode,entry['before_sha256'])
        actual=proof_read(historical,path,owner,mode)
        if runtime and name=='handoff':
            wanted=read(folder/'after'/name,rt.private,expected=entry['after_sha256'])
            must(control_handoff_values(actual)==control_handoff_values(wanted) and
                 env_values(actual).get('R25_CORE_RELEASE_POLICY_SHA256')==env_values(wanted).get('R25_CORE_RELEASE_POLICY_SHA256'),
                 'community_code_runtime_handoff')
        else:must(sha(actual) in (set(entry.values()) if phase=='mixed' else {entry[phase+'_sha256']}),
                  'community_code_live_target_drift:'+name)
        if saved.exists():history[path]=(saved,rt.private,entry['before_sha256'])
    after=code_controller_render(rt,plan,before,historical=historical)
    must(all(sha(after[n])==plan['files'][n]['after_sha256'] for n in after),'community_code_render_changed')
    for name,raw in after.items():
        saved=folder/'after'/name
        if saved.exists():must(read(saved,rt.private)==raw,'community_code_after_image')
        else:must(phase=='before','community_code_missing_after_image')
    # Runtime succession may supply independently verified preimages. The
    # original Code proof still supplies only its own three fixed targets.
    effective=applied_reference_publication(rt,proof_json(historical,rt.preserved()['policy'],rt.private),
                 env_values(before['handoff']),historical=history)
    if not runtime:revision_stopped(rt);revision_apps_committed(rt)
    return effective,after


def prepare_code_controller(rt,request,review):
    must(set(request)=={'schema','deploy','controller_deploy','community_deploy',
         'community_source_provenance','review_evidence_sha256'} and
         request['schema']=='R25_COMMUNITY_CODE_CONTROLLER_REQUEST_V1','community_code_controller_request')
    must(sha(review)==digest(request['review_evidence_sha256']),'community_code_review_digest')
    with rt.lease():
        must(not (rt.store/'COMMUNITY_CODE_PUBLICATION_ACTIVE.json').exists(),'community_code_controller_already_installed')
        parent=json_read(rt.store/'REFERENCE_PUBLICATION_ACTIVE.json',rt.private)
        _,community=knowledge_community_bundle(rt,request['community_deploy'],request['controller_deploy'])
        plan=dict(request,schema=CODE_CONTROLLER_SCHEMA,reference_sha256=parent['approval_sha256'],
                  community_cli_sha256=sha(community['community_host_cli.py']),core_runtime=code_core_runtime(rt),
                  lease=community_upgrade_lease(rt),preserved={n:sha(read(p,rt.private)) for n,p in rt.preserved().items()})
        before={n:read(*rt.targets()[n]) for n in CODE_CONTROLLER_TARGETS}
        after=code_controller_render(rt,plan,before)
        plan['files']={n:{'before_sha256':sha(before[n]),'after_sha256':sha(after[n])} for n in before}
        ident=sha(encoded(plan));folder=code_controller_folder(rt,ident)
        verify_code_controller(rt,plan,folder,'before');rt.mkdir(folder)
        for name,raw in [('UNSIGNED_PLAN.json',encoded(plan)),('review.json',review)]:
            path=folder/name
            if path.exists():must(read(path,rt.private)==raw,'community_code_preparation_conflict')
            else:rt.atomic(path,raw)
    return {'outcome':'COMMUNITY_CODE_CONTROLLER_PREPARED_NOT_INSTALLED','approval_sha256':ident,'folder':str(folder)}


def load_code_controller(rt,ident):
    folder=code_controller_folder(rt,ident);plan=json_read(folder/'approval.json',rt.private,ident)
    must(read(folder/'UNSIGNED_PLAN.json',rt.private,expected=ident)==encoded(plan),'community_code_exact_controller_approval')
    read(folder/'review.json',rt.private,expected=plan['review_evidence_sha256'])
    return plan,folder


def install_code_controller(rt,ident,*,recover=False,fault=None):
    plan,folder=load_code_controller(rt,ident)
    journal=folder/'journal.json';marker=rt.store/'COMMUNITY_CODE_PUBLICATION_ACTIVE.json'
    installed={'schema':CODE_CONTROLLER_SCHEMA,'approval_sha256':ident,'phase':'INSTALLED'}
    if journal.exists():
        record=json_read(journal,rt.private)
        must(record['schema']==CODE_CONTROLLER_SCHEMA and record['approval_sha256']==ident,'community_code_controller_journal')
        if record['phase']=='INSTALLED':
            applied_code_publication(rt,json_read(rt.preserved()['policy'],rt.private),env_values(read(rt.targets()['handoff'][0],rt.private)))
            rt.supervise('start');return {'outcome':'COMMUNITY_CODE_CONTROLLER_INSTALLED_VERIFIED','approval_sha256':ident}
        must(recover and record['phase']=='INSTALL_INTENT','community_code_controller_explicit_recovery_required')
    else:
        must(not recover,'community_code_controller_not_started')
        must(not marker.exists(),'community_code_foreign_controller_marker')
        verify_code_controller(rt,plan,folder,'before')
    safe=False
    try:
        if recover:rt.require_watchdog_stopped()
        else:rt.supervise('stop')
        with rt.lease():
            rt.require_watchdog_stopped()
            _,after=verify_code_controller(rt,plan,folder,'mixed' if recover else 'before')
            for side in ('before','after'):rt.mkdir(folder/side)
            for name in CODE_CONTROLLER_TARGETS:
                for side in ('before','after'):
                    path=folder/side/name
                    if path.exists():read(path,rt.private,expected=plan['files'][name][side+'_sha256'])
                    else:rt.atomic(path,after[name] if side=='after' else read(*rt.targets()[name]))
            rt.write_state(journal,dict(installed,phase='INSTALL_INTENT'))
            for name in CODE_CONTROLLER_TARGETS:
                path,owner,mode=rt.targets()[name];entry=plan['files'][name];current=sha(read(path,owner,mode))
                if current!=entry['after_sha256']:
                    must(current==entry['before_sha256'],'community_code_install_drift')
                    rt.atomic(path,after[name],before=current,owner=owner,mode=mode)
                if fault:fault(name)
            verify_code_controller(rt,plan,folder,'after')
            value={'schema':CODE_CONTROLLER_SCHEMA,'approval_sha256':ident}
            if marker.exists():must(json_read(marker,rt.private)==value,'community_code_foreign_controller_marker')
            else:rt.atomic(marker,encoded(value))
            rt.write_state(journal,installed)
            applied_code_publication(rt,json_read(rt.preserved()['policy'],rt.private),env_values(read(rt.targets()['handoff'][0],rt.private)))
            safe=True
    finally:
        if not safe:
            try:
                with rt.lease():
                    must(not marker.exists(),'community_code_controller_marker_present')
                    verify_code_controller(rt,plan,folder,'before');safe=True
            except Exception:pass
        if safe:rt.supervise('start')
    return {'outcome':'COMMUNITY_CODE_CONTROLLER_INSTALLED','approval_sha256':ident}


def applied_code_publication(rt,value,handoff):
    marker=json_read(rt.store/'COMMUNITY_CODE_PUBLICATION_ACTIVE.json',rt.private)
    ident=digest(marker.get('approval_sha256'))
    must(marker=={'schema':CODE_CONTROLLER_SCHEMA,'approval_sha256':ident},'community_code_controller_pointer')
    plan,folder=load_code_controller(rt,ident)
    must(json_read(folder/'journal.json',rt.private)=={'schema':CODE_CONTROLLER_SCHEMA,
         'approval_sha256':ident,'phase':'INSTALLED'},'community_code_controller_not_installed')
    effective,_=verify_code_controller(rt,plan,folder,'after',runtime=True)
    must(value==json_read(rt.preserved()['policy'],rt.private) and
         handoff==env_values(read(rt.targets()['handoff'][0],rt.private)),'community_code_overlay_arguments')
    effective['controllers']['lifecycle_adapter.py']=plan['files']['lifecycle']['after_sha256']
    return effective


def assistant_rollout_history(rt, approval, folder):
    """Use only the fixed targets retained by the approved controller installer."""
    targets=publication_targets(rt)
    history={}
    for name, entry in {**approval['files'],**approval['operational']}.items():
        if name=='assistant_rollout_binding.py':
            must(entry['before_sha256'] is None,'assistant_rollout_new_binding_module')
            continue
        target,_,_=targets[name]
        before=folder/'before'/name
        want=entry['before_sha256']
        read(before,rt.private,expected=digest(want))
        history[target]=(before,rt.private,want)
    for key, name, digest_name in (
            ('core-current','ILLUSTRATION_CORE_CURRENT.json','core_current_sha256'),
            ('original-controller-active','CONTROL_UPGRADE_ACTIVE.json','control_active_sha256')):
        before=folder/'before'/name
        want=digest(approval['assistant_rollout'][digest_name])
        read(before,rt.private,expected=want)
        history[rt.preserved()[key]]=(before,rt.private,want)
    return history


def assistant_rollout_successor_history(rt, ancestry):
    (approval, folder), (parent, parent_folder) = ancestry[-2:]
    history = assistant_rollout_history(rt, parent, parent_folder)
    # The first illustration controller did not replace the Core publisher.
    # Its exact successor preimage still belongs to the Reference proof.
    targets = publication_targets(rt)
    target, _, _ = targets['core_publish.py']
    archived = folder/'before/core_publish.py'
    wanted = digest(approval['files']['core_publish.py']['before_sha256'])
    must(target not in history, 'illustration_successor_publisher_history_overlap')
    read(archived, rt.private, expected=wanted)
    history[target] = (archived, rt.private, wanted)
    # The Reference proof uses the preimage from the first approved change.
    # Check every subsequent preimage against the previous revision before
    # using that archive in place of the current, separately verified file.
    modules = {'assistant_release.py', 'assistant_backup.py', 'assistant_runtime.py'}
    validator = {'assistant_release.py'}
    latest = {}
    migration_seen = False
    for successor, successor_folder in reversed(ancestry[:-1]):
        proof = successor.get('successor', {})
        files = successor['files']
        changed = modules & files.keys()
        reason = 'illustration_successor_migration_history_binding'
        if 'retained_web' in proof:
            retained = proof['retained_web']
            reason = 'illustration_retained_web_module_history_binding'
            must(type(retained) is dict and retained.keys() == {'core_transaction_id'} and
                 'migrations' not in proof and changed == modules, reason)
            digest(retained['core_transaction_id'], 32)
        elif 'migrations' in proof:
            migrations = proof['migrations']
            must(not migration_seen and changed == validator and type(migrations) is list and
                 len(migrations) == 19 and type(migrations[-1]) is dict and
                 migrations[-1].get('version') == 'V019', reason)
            migration_seen = True
        else:
            if changed - validator:
                reason = 'illustration_retained_web_module_history_binding'
            must(not changed, reason)

        for name in sorted(changed):
            entry = files[name]
            must(type(entry) is dict and entry.keys() == {'before_sha256', 'after_sha256'}, reason)
            before = digest(entry['before_sha256'])
            target = targets[name][0]
            archived = successor_folder / 'before' / name
            if name in latest:
                must(before == latest[name], 'illustration_retained_web_module_history_chain')
            else:
                must(target not in history, reason)
                history[target] = (archived, rt.private, before)
            read(archived, rt.private, expected=before)
            latest[name] = digest(entry['after_sha256'])

    for name, after in latest.items():
        target, owner, mode = targets[name]
        read(target, owner, mode, expected=after)
    return history


def applied_assistant_rollout(rt,value,handoff,controller):
    path,owner,mode=rt.targets()['publisher-guard']
    guard_sha=digest(value['runtime_modules']['core_release_guard.py'])
    marker=json_read(rt.preserved()['original-controller-active'],rt.private)
    ident=digest(marker.get('approval_sha256'))
    must(marker=={'schema':'R25_CORE_CONTROLLER_UPGRADE_ACTIVE_V1','approval_sha256':ident},
         'assistant_rollout_active_approval_binding')
    candidate=json_read(rt.root/'runtime/core-publications/controller-upgrades'/ident/'approval.json',rt.private,ident)
    if 'controller_refresh' in candidate:
        guard_sha=digest(candidate['files']['core_release_guard.py']['after_sha256'])
        must(handoff.get('R25_CORE_RELEASE_GUARD_SHA256')==guard_sha and
             candidate['operational']['guard']['after_sha256']==guard_sha, 'assistant_rollout_guard_binding')
    raw=read(path,owner,mode,guard_sha)
    spec=importlib.util.spec_from_file_location('_r25_assistant_rollout_vmm_guard',path)
    guard=importlib.util.module_from_spec(spec)
    sys.modules[spec.name]=guard
    exec(compile(raw,str(path),'exec',dont_inherit=True),guard.__dict__)
    must(guard.ROOT==rt.root,'assistant_rollout_fixed_root')
    approval,folder,_=guard.load_assistant_rollout_approval(value,ident)
    must(sha(controller)==approval['files']['vmm_controller.py']['after_sha256'],
         'assistant_rollout_controller_digest')
    live=read(rt.targets()['handoff'][0],rt.private)
    must(handoff==env_values(live),'assistant_rollout_live_handoff_arguments')
    want=read(folder/'after/handoff',rt.private,
              expected=approval['operational']['handoff']['after_sha256'])
    approved_env=env_values(want)
    must(control_handoff_values(want)==control_handoff_values(live) and
         handoff.get('R25_CORE_RELEASE_POLICY_SHA256')==approval['operational']['policy']['after_sha256'] and
         all(handoff.get(key)==approved_env.get(key) for key in approved_env if key.startswith('R25_AI_RELEASE_')),
         'assistant_rollout_handoff_binding')
    # This proof can see an authorized in-flight JAR transition. The Java
    # launcher and Community CLI independently enforce their start phases.
    guard.verify_assistant_rollout_core(value,approval,folder,preserve_only=True)
    code_id=digest(approval['assistant_rollout']['community']['code_controller_sha256'])
    marker=json_read(rt.store/'COMMUNITY_CODE_PUBLICATION_ACTIVE.json',rt.private)
    must(marker=={'schema':CODE_CONTROLLER_SCHEMA,'approval_sha256':code_id},
         'assistant_rollout_code_pointer')
    code,code_folder=load_code_controller(rt,code_id)
    must(json_read(code_folder/'journal.json',rt.private)=={
         'schema':CODE_CONTROLLER_SCHEMA,'approval_sha256':code_id,'phase':'INSTALLED'},
         'assistant_rollout_code_not_installed')
    if guard.is_assistant_rollout_successor(value):
        def read_parent(path, expected):
            return json_read(path, rt.private, expected)

        ancestry = [(approval, folder), *guard.load_assistant_rollout_ancestry(approval, read=read_parent)]
        # The Community proof predates the initial rollout and uses the
        # preimages archived by the specific successor that changed each file.
        history = assistant_rollout_successor_history(rt, ancestry)
    else:
        history = assistant_rollout_history(rt, approval, folder)
    verify_code_controller(rt,code,code_folder,'after',runtime=True,historical=history,
                           read_archived_jar=guard.read_file)
    if 'controller_refresh' in approval:
        effective = copy.deepcopy(value)
        effective['controllers']['core_release_guard.py'] = guard_sha
        effective['runtime_modules']['core_release_guard.py'] = guard_sha
        return effective
    return value


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('command',choices=['prepare','preflight','bind','recover','rollback','prepare-role','bind-role','recover-role',
        'prepare-modules','prepare-module-successor','preflight-modules','bind-modules','recover-modules',
        'prepare-visibility','preflight-visibility','apply-visibility','recover-visibility','restore-visibility',
        'prepare-community-supervision','preflight-community-supervision','install-community-supervision','recover-community-supervision',
        'prepare-community-code','preflight-community-code','install-community-code','recover-community-code'])
    parser.add_argument('--request-sha256');parser.add_argument('--approval-sha256');args=parser.parse_args()
    try:
        must(os.geteuid()==0 and sys.platform.startswith('linux'),'root_linux_required')
        rt=Runtime();ident=args.request_sha256 if args.command in {'prepare','prepare-role','prepare-modules','prepare-module-successor','prepare-visibility','prepare-community-supervision','prepare-community-code'} else args.approval_sha256;digest(ident)
        if args.command.endswith('-community-code'):
            if args.command=='prepare-community-code':
                inputs=rt.store/'community-code-inputs'/ident
                request=json_read(inputs/'request.json',rt.private,ident)
                formal,_=revision_bundles(rt,request['deploy'],request['controller_deploy'])
                must(Path(__file__).absolute()==formal/'vmm_controller.py','formal_execution_path')
                result=prepare_code_controller(rt,request,read(inputs/'review.json',rt.private))
            else:
                plan,folder=load_code_controller(rt,ident);formal,_,_=code_controller_sources(rt,plan)
                must(Path(__file__).absolute()==formal/'vmm_controller.py','formal_execution_path')
                if args.command=='preflight-community-code':
                    with rt.lease():verify_code_controller(rt,plan,folder,'before')
                    result={'outcome':'COMMUNITY_CODE_CONTROLLER_PREFLIGHT_PASS','approval_sha256':ident}
                else:result=install_code_controller(rt,ident,recover=args.command=='recover-community-code')
            print(json.dumps(result));return 0
        if args.command.endswith('-community-supervision'):
            if args.command=='prepare-community-supervision':
                inputs=rt.store/'community-supervision-inputs'/ident
                request=json_read(inputs/'request.json',rt.private,ident)
                formal,_=revision_bundles(rt,request['deploy'],request['controller_deploy'])
                must(Path(__file__).absolute()==formal/'vmm_controller.py','formal_execution_path')
                result=prepare_community_supervision(rt,request,read(inputs/'review.json',rt.private))
            else:
                plan,folder=community_upgrade_load(rt,ident)
                formal,_,_=community_upgrade_sources(rt,plan)
                must(Path(__file__).absolute()==formal/'vmm_controller.py','formal_execution_path')
                if args.command=='preflight-community-supervision':
                    with rt.lease():community_upgrade_verify(rt,plan,folder,'before')
                    result={'outcome':'COMMUNITY_SUPERVISION_PREFLIGHT_PASS','approval_sha256':ident}
                else:result=install_community_supervision(rt,ident,recover=args.command=='recover-community-supervision')
            print(json.dumps(result));return 0
        if args.command.endswith('-visibility'):
            if args.command=='prepare-visibility':
                inputs=rt.store/'catalog-visibility-inputs'/ident
                request=json_read(inputs/'request.json',rt.private,ident)
                formal,_=revision_bundles(rt,request['deploy'],request['controller_deploy'])
                must(Path(__file__).absolute()==formal/'vmm_controller.py','formal_execution_path')
                result=prepare_catalog_visibility(rt,request,manifest_raw=read(inputs/'manifest.json',rt.private),
                    preimages_raw=read(inputs/'preimages.json',rt.private),review_raw=read(inputs/'review.json',rt.private))
            else:
                folder=visibility_folder(rt,ident)
                plan=json_read(folder/'UNSIGNED_PLAN.json',rt.private,ident)
                formal,_=revision_bundles(rt,plan['deploy'],plan['controller_deploy'])
                must(Path(__file__).absolute()==formal/'vmm_controller.py','formal_execution_path')
                host=VisibilityHost(rt,plan,folder)
                if args.command=='preflight-visibility':
                    with rt.lease():
                        host.guard('lease',rt.fd);visibility_proof(rt,plan,folder,phase='before');revision_stopped(rt)
                        must(host.database('observe')=='before','visibility_preflight_data')
                        host.guard('eligible',rt.fd)
                    result={'outcome':'VISIBILITY_PREFLIGHT_PASS_NOT_APPLIED'}
                else:
                    approval=read(rt.store/'catalog-visibility-approvals'/(ident+'.json'),rt.private,expected=ident)
                    must(approval==encoded(plan),'visibility_exact_approval_bytes')
                    with rt.lease():
                        host.guard('lease',rt.fd)
                        if (folder/'approval.json').exists():read(folder/'approval.json',rt.private,expected=ident)
                        else:rt.atomic(folder/'approval.json',approval)
                    result={'outcome':visibility_execute(rt,ident,database=host.database,guard=host.guard,supervise=host.supervise,
                        recover=args.command=='recover-visibility',restore=args.command=='restore-visibility')}
            print(json.dumps(result));return 0
        if args.command.endswith('-modules') or args.command=='prepare-module-successor':
            if args.command=='recover-modules' and not (revision_transaction(rt,ident)/'journal.json').exists():
                print(json.dumps({'outcome':'MODULE_NOT_STARTED'}));return 0
            if args.command=='recover-modules':source=revision_transaction(rt,ident)/'approval.json'
            elif args.command=='prepare-module-successor':source=rt.store/'module-successor-inputs'/ident/'request.json'
            elif args.command=='prepare-modules':source=rt.store/'MODULE_REQUEST.json'
            else:
                incoming=rt.store/'module-successor-approvals'/(ident+'.json')
                source=incoming if incoming.exists() else rt.store/'MODULE_APPROVAL.json'
            p=json_read(source,rt.private,ident)
            folder,_=revision_bundles(rt,p['deploy'],p['controller_deploy'])
            must(Path(__file__).absolute()==folder/'vmm_controller.py','formal_execution_path')
            result={'prepare-modules':prepare_module_revision,'prepare-module-successor':lambda r,i:prepare_module_revision(r,i,successor=True),'preflight-modules':preflight_module_revision,
                    'bind-modules':bind_module_revision,'recover-modules':recover_module_revision}[args.command](rt,ident)
            print(json.dumps(result));return 0
        if args.command.endswith('-role'):
            if args.command=='recover-role' and not (role_transaction(rt,ident)/'journal.json').exists():
                print(json.dumps({'outcome':'ROLE_NOT_STARTED'}));return 0
            rolep=(json_read(role_transaction(rt,ident)/'approval.json',expected=ident) if args.command=='recover-role' else
                   json_read(rt.store/('ROLE_REQUEST.json' if args.command=='prepare-role' else 'ROLE_APPROVAL.json')))
            p=load_plan(rt,digest(rolep['controller_approval_sha256']),True)[0]
            folder,_=verify_bundle(rt,p['deploy']);must(Path(__file__).absolute()==folder/'vmm_controller.py','formal_execution_path')
        elif args.command!='recover' or (rt.store/'transactions'/ident/'journal.json').exists():
            p=(load_plan(rt,ident,True)[0] if args.command in {'recover','rollback'} else
               json_read(rt.store/('REQUEST.json' if args.command=='prepare' else 'APPROVAL.json')))
            folder,_=verify_bundle(rt,p['deploy']);must(Path(__file__).absolute()==folder/'vmm_controller.py','formal_execution_path')
        result={'prepare':prepare,'preflight':preflight,'bind':bind,'recover':recover,'rollback':lambda r,i:recover(r,i,rollback=True),
                'prepare-role':prepare_role,'bind-role':bind_role,'recover-role':recover_role}[args.command](rt,ident)
        print(json.dumps(result));return 0
    except (Refused,OSError,ValueError,KeyError,zipfile.BadZipFile) as e:
        print(json.dumps({'outcome':'VMM_CONTROLLER_REFUSED','reason':str(e) if isinstance(e,Refused) else type(e).__name__}));return 65

if __name__=='__main__':sys.dont_write_bytecode=True;raise SystemExit(main())
