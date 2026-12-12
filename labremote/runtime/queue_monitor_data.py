"""Read-only Queue result adapters. Never execute a workflow or query hardware."""
import ast
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
from .workflow_queue import expand_steps, workflow_jobs,validate_plan
from .monitor_config import is_ent, result_kind, matches
from .workflow_result import display_status


def kinds(job):
    """Inspect source without importing it. Unknown workflows retain a generic panel."""
    from .monitor_config import detected
    return sorted(detected(job)) or ['generic']


def preview(plan):
    if plan.get('jobs'):plan=validate_plan(plan)
    return dict(schema_version=1,queue_id='preview',status='preview',folder='',plan=deepcopy(plan),steps=expand_steps(plan))


def group_key(step):
    # The outer Queue repetition is separate from a group's own accumulating cycles.
    return (step.get('iteration',1),step.get('group_id','job:'+step.get('job_id',step['step_id'])))


def settings_key(settings):
    return hashlib.sha256(json.dumps(settings,sort_keys=True,ensure_ascii=False).encode()).hexdigest()[:12]


def pool_spam(analyses):
    """Pool sufficient statistics per target, then equally weight the two targets."""
    if any(a.get('detector_count',1)==2 for a in analyses):
        from labremote.experiments.characterization.shared.pulse_model import detector_data
        prepared=[detector_data(a) for a in analyses]
        roles=[role for role in ('PMT','PMT2','SUM') if any(role in a for a in prepared)]
        channels={role:pool_spam([a[role] for a in prepared if role in a]) for role in roles}
        return dict(channels['PMT'],detector_count=2,detectors=channels)
    states=[]
    for condition in (0,1):
        rows=[s for a in analyses for s in a['states'] if s['condition']==condition]
        totals={k:sum(s[k] for s in rows) for k in ('N_attempts','N_success','N_received','N_error')}
        n=totals['N_received'];error=totals['N_error']/n if n else None
        states.append(dict(condition=condition,**totals,spam_error=error))
    errors=[s['spam_error'] for s in states]
    return dict(states=states,spam_fidelity=1-sum(errors)/2 if all(e is not None for e in errors) else None)


def pool_ent(records):
    from labremote.experiments.entanglement.plotting import Accumulator
    if not records:return None,None
    c=records[0]['settings'];acc=Accumulator(c)
    for record in records:
        if record['settings']!=c or record.get('fpga')!=records[0].get('fpga'):raise ValueError('Different entanglement settings or FPGA cannot be pooled')
        for b in record['batches']:
            acc.add(dict(b,batch=len(acc.batches)))
    return c,acc.data()


class EntPool:
    """Append-only fast path, rebuilding safely on replacement/reordering."""
    def __init__(self):
        self.settings=None;self.batches=[];self.acc=None;self.value=(None,None)

    def update(self,records):
        from labremote.experiments.entanglement.plotting import Accumulator
        if not records:
            self.__init__();return self.value
        c=records[0]['settings']
        if any(r['settings']!=c or r.get('fpga')!=records[0].get('fpga') for r in records):raise ValueError('Different entanglement settings or FPGA cannot be pooled')
        batches=[b for r in records for b in r['batches']]
        identity=(c,records[0].get('fpga'))
        prefix=(self.settings==identity and len(batches)>=len(self.batches)
                and all(a is b or a==b for a,b in zip(self.batches,batches)))
        if prefix and len(batches)==len(self.batches):return self.value
        if not prefix:self.acc=Accumulator(c);self.batches=[];self.settings=deepcopy(identity)
        for b in batches[len(self.batches):]:self.acc.add(dict(b,batch=len(self.acc.batches)))
        self.batches=batches;self.value=(c,self.acc.data())
        return self.value


class ResultStore:
    """One reader thread. UI notifications invalidate only the owning step.

    Callers without a change set retain the stat-validated archive/export API.
    An empty change set explicitly means no file notification, not a full scan.
    """
    def __init__(self):
        self.cache={};self.directories={};self.record_cache={};self.pools={};self.revision=0
        self.step_cache={};self.group_cache={};self.spam_pools={};self.watch_paths=set()
        self.slot_cache={}
        self.plan=None;self.jobs={};self.monitors={};self.job_kinds={}

    @staticmethod
    def path_key(path):
        return os.path.normcase(os.path.abspath(path))

    def watch_parent(self,path):
        # Also watch the nearest existing ancestor of a not-yet-created result.
        path=Path(path)
        while not path.is_dir() and path!=path.parent:path=path.parent
        self.watch_paths.add(str(path))

    def discover(self,folder):
        folder=Path(folder)
        if folder.is_file():
            self.watch_parent(folder.parent);return [folder.resolve()]
        found=[];pending=[folder]
        while pending:
            current=pending.pop()
            try:stamp=current.stat().st_mtime_ns
            except FileNotFoundError:
                removed=self.directories.pop(current,None)
                if removed:pending.extend(removed[1])
                self.watch_paths.discard(str(current))
                if removed:
                    for path in removed[2]:self.watch_paths.discard(str(path))
                self.watch_parent(current.parent);continue
            self.watch_paths.add(str(current))
            old=self.directories.get(current)
            if old is None or old[0]!=stamp:
                children=[];files=[]
                with os.scandir(current) as entries:
                    for entry in entries:
                        if entry.is_dir(follow_symlinks=False):children.append(Path(entry.path))
                        elif entry.name in ('result.json','results.json','samples.json'):
                            files.append(Path(entry.path).resolve())
                if old:
                    for path in set(old[2])-set(files):self.watch_paths.discard(str(path))
                    pending.extend(set(old[1])-set(children))
                old=(stamp,children,files);self.directories[current]=old
            pending.extend(old[1]);found.extend(old[2])
        return found

    @staticmethod
    def stamp(path):
        try:
            stat=path.stat();return stat.st_mtime_ns,stat.st_size
        except FileNotFoundError:return None

    def records(self,state,step,warnings,changed_paths=None):
        if not state.get('folder') or not step.get('directory'):return []
        root=Path(state['folder']);directory=root/step['directory']
        roots=[directory]
        for name in step.get('result',{}).get('result_paths',[]):
            path=Path(name);roots.append(path if path.is_absolute() else root/path)
        key=(str(directory),step['step_id'])
        metadata=(step.get('status'),step.get('result_file'),step.get('result',{}))
        old_step=self.step_cache.get(key)
        owners=[self.path_key(p) for p in roots]
        if step.get('result_file'):owners.append(self.path_key(root/step['result_file']))
        if old_step is not None and changed_paths is not None and old_step[0]==metadata:
            owners.extend(old_step[4])
            affected=any(path==owner or path.startswith(owner+os.sep)
                         or (owner.startswith(path+os.sep) and owner not in old_step[3])
                         for path in changed_paths for owner in owners)
            if not affected:
                warnings.extend(old_step[2]);return old_step[1]
        files=set(p for folder in dict.fromkeys(roots) for p in self.discover(folder))
        dependencies=set(files)
        for path in files:dependencies.update((path.parent/'configuration.json',path.parent/'analysis.json'))
        if step.get('result_file'):dependencies.add(root/step['result_file'])
        # result_paths may name a JSON file outside the step directory. Its
        # sidecars and parent notifications must invalidate the same result.
        extra={p.parent for p in dependencies if not any(p.parent==r or r in p.parent.parents for r in roots)}
        known={self.path_key(p) for p in [*roots,*extra] if p.exists()}
        extra_owners={self.path_key(p) for p in extra}
        signature=(tuple((str(p),self.stamp(p)) for p in sorted(dependencies)),
                   settings_key(step['result']['value']) if step.get('result',{}).get('value') is not None else None)
        old=self.record_cache.get(key)
        if old is not None and old[0]==signature:
            self.step_cache[key]=(deepcopy(metadata),old[1],[],known,extra_owners)
            return old[1]
        errors=[]
        result=self._records(state,step,errors,files)
        self.revision+=1
        previous={r['path']:r for r in old_step[1]} if old_step else {}
        for i,record in enumerate(result):
            saved=previous.get(record['path'])
            if saved is not None and all(saved.get(k) is v or saved.get(k)==v for k,v in record.items()):
                result[i]=saved;continue
            record['_revision']=self.revision
            record['_profile']=settings_key(record['settings'])
            if record['kind']=='spam':
                from .queue_spam_stats import prepare,fidelities
                try:record['_spam']=prepare(record['analysis'])
                except (KeyError,ValueError,TypeError) as exc:
                    errors.append(f'{step["step_id"]} · SPAM: {exc}')
                    record['_spam']=dict(basis='PMT1+PMT2',states=[None,None],threshold=None)
                record['_summary_fidelity']=fidelities(record['_spam']['states'])[0]
            if is_ent(record['kind']):
                record['_summary']=f"{sum(b['heralded'] for b in record['batches'])} herald / {sum(b['attempts'] for b in record['batches']):,} trials"
                if record.get('reason'):record['_summary']+=' · '+record['reason']
        if not errors:self.record_cache[key]=(signature,result)
        else:self.record_cache.pop(key,None)
        self.step_cache[key]=(deepcopy(metadata),result,errors,known,extra_owners)
        warnings.extend(errors)
        return result

    def read(self,path):
        path=Path(path)
        try:stat=path.stat()
        except FileNotFoundError:
            self.watch_paths.discard(str(path));self.cache.pop(str(path.resolve()),None);raise
        stamp=(stat.st_mtime_ns,stat.st_size);self.watch_paths.update((str(path),str(path.parent)))
        key=str(path.resolve());old=self.cache.get(key)
        if old and old[0]==stamp:return old[1]
        from .json_storage import read_json
        value=read_json(path)
        self.cache[key]=(stamp,value)
        return value

    def _records(self,state,step,warnings,discovered):
        root=Path(state['folder']);directory=root/step['directory']
        files={p for p in discovered if p.name!='samples.json'}
        output=[];seen=set()
        for path in sorted(files):
            try:
                d=self.read(path);kind=d.get('experiment');base=path.parent
                identity=(kind,d.get('run_id') or d.get('folder') or str(base))
                if identity in seen:continue
                previous=len(output)
                if kind in ('entanglement','entanglement_no_mirror'):
                    from importlib import import_module
                    validate=import_module('labremote.experiments.'+kind+'.config').validate
                    from labremote.devices.fpga.mapping import editing_settings
                    # Saved results validate numeric settings without a connected/live FPGA.
                    with editing_settings():c=validate(d['configuration']['settings'])
                    batches=[b['measurement'] for b in d['batches'] if b['status']=='completed']
                    # Failed/aborted FPGA batches are excluded, including during live reads.
                    output.append(dict(kind=result_kind(kind),fpga=d['configuration'].get('fpga'),settings=c,batches=batches,status=d['status'],path=str(path),
                                       reason=d.get('reason',''),outcome=d.get('outcome'),
                                       excluded=sum(b['status']!='completed' for b in d['batches'])))
                elif kind=='spam':
                    c=self.read(base/'configuration.json')['settings'];a=self.read(base/'analysis.json')
                    output.append(dict(kind='spam',settings=c,analysis=a,chamber=d.get('chamber'),status=d['status'],path=str(path)))
                elif kind=='rabi_scan':
                    c=self.read(base/'configuration.json')['settings']
                    output.append(dict(kind=kind,settings=c,points=self.read(base/'points.json'),chamber=d['chamber'],status=d['status'],path=str(path)))
                elif 'samples' in d and 'dac' in d:
                    output.append(dict(kind='ion',settings=d['settings'],samples=d['samples'],status=d['status'],path=str(path)))
                if len(output)>previous:seen.add(identity)
            except Exception as exc:warnings.append(f'{step["step_id"]} · {path.name}: {exc}')
        # Ion Check checkpoints exist before its final result; replace, never append to it.
        if not any(r['kind']=='ion' for r in output):
            for path in sorted(p for p in discovered if p.name=='samples.json' and directory in p.parents):
                try:
                    cfg=self.read(path.parent/'configuration.json')
                    if cfg.get('experiment')=='ion_check' or cfg.get('dac') in ('not_connected','not_implemented'):
                        output.append(dict(kind='ion',settings=cfg['settings'],samples=self.read(path),status='running',path=str(path.parent/'result.json')))
                except Exception as exc:warnings.append(f'{step["step_id"]}: {exc}')
        # Legacy frozen Ion Check workflow stores history in the workflow return value.
        if not any(r['kind']=='ion' for r in output) and step.get('result_file'):
            try:
                d=self.read(root/step['result_file']);value=d.get('value')
                if isinstance(value,dict) and isinstance(value.get('history'),list):
                    c={'threshold_'+k:v for k,v in value.get('thresholds',{}).items()}
                    output.append(dict(kind='ion',settings=c,samples=value['history'],status=d['status'],path=str(root/step['result_file'])))
            except Exception as exc:warnings.append(f'{step["step_id"]}: {exc}')
        if not any(r['kind']=='ion' for r in output):
            value=step.get('result',{}).get('value')
            if isinstance(value,dict) and isinstance(value.get('history'),list):
                c={'threshold_'+k:v for k,v in value.get('thresholds',{}).items()}
                output.append(dict(kind='ion',settings=c,samples=value['history'],status=step['status'],path=str(directory/'result.json')))
        return output

    def snapshot(self,state,changed_paths=None):
        from .queue_archive import hydrate
        state=hydrate(state)
        from .monitor_config import settings
        plan=state.get('plan',{})
        if plan!=self.plan:
            self.plan=deepcopy(plan);self.group_cache.clear();self.slot_cache.clear()
            self.jobs={j['id']:j for j in workflow_jobs(plan.get('jobs',[]))}
            self.monitors={jid:settings(job) for jid,job in self.jobs.items()}
            self.job_kinds={jid:([m['kind']] if m['kind']!='none' else []) for jid,m in self.monitors.items()}
        paths=None if changed_paths is None else {self.path_key(p) for p in changed_paths}
        prepared={};warnings=[];group_steps={}
        for step in state['steps']:
            group_steps.setdefault(group_key(step),[]).append(step)
            if step['status'] not in ('pending','skipped') and self.job_kinds.get(step.get('job_id')):
                prepared[step['step_id']]=self.records(state,step,warnings,paths)
        groups=[];cache={}
        for key,steps in group_steps.items():
            revisions=tuple((s['step_id'],tuple((r['path'],r['_revision']) for r in prepared.get(s['step_id'],[]))) for s in steps)
            old=self.group_cache.get(key)
            if old is not None and old[0]==steps and old[1]==revisions:
                group,errors=old[2:]
            else:
                built=self.build_groups(dict(state,steps=steps),prepared)
                group=built['groups'][0];errors=built['warnings']
                self.prepare_group(group)
            groups.append(group);warnings.extend(errors)
            cache[key]=old if old is not None and old[2] is group else (deepcopy(steps),revisions,group,errors)
        self.group_cache=cache
        active={(g['key'],s['job_id'],s['profile']) for g in groups for s in g['slots']}
        self.pools={k:v for k,v in self.pools.items() if k[:3] in active}
        self.spam_pools={k:v for k,v in self.spam_pools.items() if k in active}
        active_slots={(g['key'],s['job_id'],s['kind'],s['profile']) for g in groups for s in g['slots']}
        self.slot_cache={k:v for k,v in self.slot_cache.items() if k in active_slots}
        return dict(state=state,groups=groups,warnings=warnings)

    @staticmethod
    def prepare_group(group):
        cycles={};records_by_step={}
        for step in group['steps']:
            cycles.setdefault(step.get('group_iteration',step['job_repeat']),[]).append(step['status'])
        done=sum(all(s=='completed' for s in statuses) for statuses in cycles.values())
        states={s['status'] for s in group['steps']}
        active=next((s['name'] for s in group['steps'] if s['status']=='running'),'')
        status='실행 중' if 'running' in states else '실패' if 'failed' in states else '완료' if done==len(cycles) else '대기/중단'
        early=sum(display_status(s['status'],s.get('result'))=='조기 종료' for s in group['steps'])
        if early:status+=f' · 조기 종료 {early}건'
        group['_progress']=(done,len(cycles),active,status)
        for slot in group['slots']:
            for record in slot['records']:records_by_step.setdefault(record['step_id'],[]).append(record)
        rows=[]
        for step in group['steps']:
            parts=[]
            for r in records_by_step.get(step['step_id'],[]):
                if r['kind']=='ion' and r['samples']:parts.append(r['samples'][-1]['decision']+f" ({len(r['samples'])} measurements)")
                elif r['kind']=='spam':
                    f=r['_summary_fidelity'];parts.append((r.get('chamber') or step['name'])+' '+(f'{f:.2%}' if f is not None else '—'))
                elif is_ent(r['kind']):parts.append(r['_summary'])
            if not parts:parts=[step.get('result',{}).get('reason',step.get('reason',''))]
            rows.append(tuple(map(str,[step.get('group_iteration',step['job_repeat']),step['name'],step['job_repeat'],display_status(step['status'],step.get('result')),' · '.join(parts),f"{step['elapsed_s']:.2f}" if 'elapsed_s' in step else ''])))
        group['_rows']=rows

    def build_groups(self,state,prepared):
        jobs=self.jobs;monitors=self.monitors;job_kinds=self.job_kinds
        groups={};warnings=[]
        for step in state['steps']:
            key=group_key(step)
            group=groups.setdefault(key,dict(key=key,name=step.get('group_name',step['name']),iteration=key[0],steps=[],slots={}))
            group['steps'].append(step)
            job=jobs.get(step.get('job_id'),dict(name=step['name'],id=step.get('job_id',step['step_id'])))
            jid=job['id'];expected=job_kinds.get(jid,[])
            monitor=monitors.get(jid,{})
            if not expected:continue
            for kind in expected:
                group['slots'].setdefault((jid,kind,''),dict(job_id=jid,name=monitor.get('title') or job['name'],monitor=monitor,kind=kind,profile='',records=[],preview_settings=deepcopy(job.get('parameters',{}).get('settings'))))
            if step['status'] in ('pending','skipped'):continue
            records=prepared.get(step['step_id'],[])
            if not any(matches(e,r['kind']) for e in expected for r in records) and step['status']=='completed':
                warnings.append(f'{step["step_id"]} · 완료된 workflow의 측정 결과 파일을 찾지 못했습니다.')
            for record in records:
                kind=record['kind']
                if not any(matches(e,kind) for e in expected):
                    warnings.append(f'{step["step_id"]} · Monitor 종류와 결과 종류가 다릅니다: {expected[0]} / {kind}')
                    continue
                if is_ent(kind) and not record.get('fpga'):
                    from .workflow_queue import target_fpga
                    record=dict(record,fpga=target_fpga(job))
                profile=settings_key(dict(settings=record['settings'],fpga=record.get('fpga'))) if is_ent(kind) else record['_profile']
                slot=group['slots'].setdefault((jid,kind,profile),dict(job_id=jid,name=monitor.get('title') or job['name'],monitor=monitor,kind=kind,profile=profile,records=[]))
                record=dict(record,step_id=step['step_id'],cycle=step.get('group_iteration',step['job_repeat']),
                            job_repeat=step['job_repeat'],step_status=step['status'])
                slot['records'].append(record)
        for group in groups.values():
            slots=group['slots']
            for key in list(slots):
                jid,kind,profile=key
                if not profile and any(k[0]==jid and matches(kind,k[1]) and k[2] for k in slots):del slots[key]
                elif kind=='generic' and any(k[0]==jid and k[1]!='generic' for k in slots):del slots[key]
            # SPAM EA/EC have distinct settings; keep them in one workflow panel,
            # but retain profile identity for independent weighted statistics.
            spam={}
            for key,slot in list(slots.items()):
                if slot['kind']=='spam':
                    dest=spam.setdefault(slot['job_id'],dict(slot,profile='',records=[]))
                    dest['records'].extend(slot['records']);del slots[key]
            for jid,slot in spam.items():slots[jid,'spam','']=slot
            order={jid:i for i,jid in enumerate(jobs)}
            group['slots']=sorted(slots.values(),key=lambda s:order.get(s['job_id'],len(order)))
            for index,slot in enumerate(group['slots']):
                slot['variant']=sum(s['job_id']==slot['job_id'] and s['kind']==slot['kind'] for s in group['slots'])>1
                # Small GUI revision token; never serialize all photon histograms there.
                slot['_signature']=(slot['name'],slot['variant'],json.dumps(slot['monitor'],sort_keys=True),
                    tuple((r['path'],r['_revision'],r['cycle'],r['step_id'],r['step_status']) for r in slot['records']))
                slot_key=(group['key'],slot['job_id'],slot['kind'],slot['profile'])
                previous=self.slot_cache.get(slot_key)
                if previous is not None and previous['_signature']==slot['_signature']:
                    group['slots'][index]=previous;continue
                if is_ent(slot['kind']):
                    cycles={}
                    for record in slot['records']:cycles.setdefault(record['cycle'],[]).append(record)
                    views={}
                    for cycle,records in [(None,slot['records']),*cycles.items()]:
                        key=(group['key'],slot['job_id'],slot['profile'],cycle)
                        views[cycle]=self.pools.setdefault(key,EntPool()).update(records)
                    slot['_ent_views']=views
                elif slot['kind']=='spam':
                    from .queue_spam_stats import SpamPool
                    key=(group['key'],slot['job_id'],slot['profile'])
                    slot['_spam_views']=self.spam_pools.setdefault(key,SpamPool()).update(slot['records'])
                self.slot_cache[slot_key]=slot
        return dict(state=state,groups=list(groups.values()),warnings=warnings)
