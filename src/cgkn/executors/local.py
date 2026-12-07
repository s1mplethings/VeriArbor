from __future__ import annotations

import pathlib
import re
import os
import subprocess
import sys
import tempfile
import time
from dataclasses import replace
from typing import Any, Mapping

from cgkn.execution import BlockExecutionRequest, BlockExecutionResult, BlockStatus, ExecutionError, ExecutionErrorCode
from cgkn.execution.contracts import utc_now

from .protocol import ExecutorDescriptor


def _within(root: pathlib.Path, value: str | pathlib.Path = ".") -> pathlib.Path:
    path = (root / value).resolve() if not pathlib.Path(value).is_absolute() else pathlib.Path(value).resolve()
    if path != root and root not in path.parents:
        raise PermissionError("path escapes project root")
    return path


def _result(request: BlockExecutionRequest, *, status: BlockStatus, started: str, clock: float, outputs: dict[str, Any] | None = None, error: ExecutionError | None = None, observations: tuple[dict[str, Any], ...] = (), retryable: bool = False) -> BlockExecutionResult:
    return BlockExecutionResult(project_id=request.project_id, run_id=request.run_id, attempt_id=request.attempt_id, node_id=request.node_id, executor_ref=request.executor_ref, status=status, outputs=outputs or {}, test_observations=observations, error=error, started_at=started, ended_at=utc_now(), duration_ms=max(0, int((time.perf_counter() - clock) * 1000)), retryable=retryable)


class FileExecutor:
    descriptor = ExecutorDescriptor("local.file@1", "file", ("*",), ("filesystem.read", "filesystem.write"))

    def __init__(self, project_root: pathlib.Path | str):
        self.root = pathlib.Path(project_root).resolve()

    @property
    def candidate_root(self):
        return self.root

    def requires_candidate_workspace(self, request):
        return request.task_context.node_config.get('action') == 'write_file'

    def in_candidate_workspace(self, directory):
        from copy import copy
        candidate = copy(self)
        candidate.root = pathlib.Path(directory).resolve()
        return candidate

    def execute(self, request: BlockExecutionRequest) -> BlockExecutionResult:
        started, clock = utc_now(), time.perf_counter()
        config = request.task_context.node_config
        try:
            action = str(config.get("action", ""))
            path = _within(self.root, str(config.get("path", ".")))
            if action == "write_file":
                from cgkn.execution.node_effects import guard_effect
                guard_effect(request,'PERSISTENT_ARTIFACT_WRITE')
                from cgkn.execution.resource_identity import guard_output
                inputs=config.get('input_paths',request.input_values.get('input_paths',[]))
                if not isinstance(inputs,(list,tuple)):
                    raise ValueError('input_paths must be a declared path list')
                guard_output([_within(self.root,p) for p in inputs],path)
                path.parent.mkdir(parents=True, exist_ok=True)
                content = str(config.get("content", request.input_values.get("content", "")))
                path.write_text(content, encoding="utf-8")
                outputs = {"path": str(path.relative_to(self.root)), "bytes": len(content.encode("utf-8"))}
            elif action == "read_file":
                content=path.read_text(encoding='utf-8')
                offset=config.get('offset_chars',0);limit=config.get('limit_chars',len(content) or 1)
                if type(offset) is not int or offset<0 or type(limit) is not int or limit<1:raise ValueError('invalid file page')
                end=min(len(content),offset+limit)
                outputs = {"path": str(path.relative_to(self.root)), "content": content[offset:end],
                    'offset_chars':offset,'next_offset_chars':end if end<len(content) else None,'total_chars':len(content)}
            elif action == "list_files":
                outputs = {"files": sorted(str(item.relative_to(self.root)).replace("\\", "/") for item in path.rglob("*") if item.is_file())}
            else:
                raise ValueError(f"unsupported file action: {action}")
            return _result(request, status=BlockStatus.SUCCEEDED, started=started, clock=clock, outputs=outputs)
        except (OSError, ValueError, PermissionError) as exc:
            code = ExecutionErrorCode.POLICY_BLOCKED if isinstance(exc, PermissionError) else ExecutionErrorCode.EXECUTION_ERROR
            return _result(request, status=BlockStatus.FAILED, started=started, clock=clock, error=ExecutionError(code, str(exc)))


from cgkn.execution.contracts import public_invocation_contract, invocation_candidate


class CommandExecutor:
    descriptor = ExecutorDescriptor("local.command@1", "command", ("*",), ("process.execute",))
    _blocked = {"rm", "rmdir", "del", "format", "shutdown", "reboot", "diskpart", "git clean", "git reset --hard"}

    def __init__(self, project_root: pathlib.Path | str, *, invocation_specs=None):
        self.root = pathlib.Path(project_root).resolve()
        self.invocation_specs = invocation_specs

    def execute(self, request: BlockExecutionRequest) -> BlockExecutionResult:
        started, clock = utc_now(), time.perf_counter()
        config = request.task_context.node_config
        if config.get("invocation") is not None:
            return self._invoke_product(request, started, clock)
        try:
            expected = config.get("assert_dependency_stdout_contains")
            if expected is not None:
                observed = "".join(str(value.get("stdout", "")) for value in request.task_context.dependency_results.values() if isinstance(value, Mapping))
                outputs = {"expected": str(expected), "observed_stdout": observed, "matched": str(expected) in observed}
                if not outputs["matched"]:
                    return _result(request, status=BlockStatus.FAILED, started=started, clock=clock, outputs=outputs, error=ExecutionError(ExecutionErrorCode.INVALID_OUTPUT, "expected text absent from dependency stdout"))
                return _result(request, status=BlockStatus.SUCCEEDED, started=started, clock=clock, outputs=outputs, observations=({"check": "stdout_contains", "status": "PASS"},))
            command = config.get("command")
            if not isinstance(command, (list, tuple)) or not command or not all(isinstance(item, str) and item for item in command):
                raise ValueError("command must be a non-empty argv list")
            rendered = " ".join(command).lower()
            if any(re.search(r"(?<!\w)" + re.escape(token) + r"(?!\w)", rendered) for token in self._blocked):
                raise PermissionError("dangerous command rejected")
            cwd = _within(self.root, str(config.get("cwd", ".")))
            # Applications may supply a trusted minimal child environment.
            # This is not node-configurable and never grants new tool rights.
            from cgkn.execution.node_effects import child_environment
            environment = dict(self.environment_base) if hasattr(self,'environment_base') else child_environment()
            environment.update({str(key): str(value) for key, value in dict(config.get("environment", {})).items()})
            from cgkn.execution.node_effects import guard_effect
            guard_effect(request,'EXTERNAL_SUBPROCESS_EFFECT')
            completed = subprocess.run(list(command), cwd=cwd, text=True, capture_output=True, timeout=request.timeout_seconds, shell=False, env=environment, input=config.get("stdin_text"), encoding=config.get("text_encoding"))
            outputs = {"command": list(command), "cwd": str(cwd.relative_to(self.root) or "."), "returncode": completed.returncode, "stdout": completed.stdout, "stderr": completed.stderr}
            if completed.returncode:
                return _result(request, status=BlockStatus.FAILED, started=started, clock=clock, outputs=outputs, error=ExecutionError(ExecutionErrorCode.EXECUTION_ERROR, f"command exited {completed.returncode}"), retryable=True)
            return _result(request, status=BlockStatus.SUCCEEDED, started=started, clock=clock, outputs=outputs)
        except subprocess.TimeoutExpired as exc:
            return _result(request, status=BlockStatus.TIMED_OUT, started=started, clock=clock, error=ExecutionError(ExecutionErrorCode.TIMEOUT, str(exc)), retryable=True)
        except (OSError, ValueError, PermissionError) as exc:
            code = ExecutionErrorCode.POLICY_BLOCKED if isinstance(exc, PermissionError) else ExecutionErrorCode.CONTRACT_ERROR
            return _result(request, status=BlockStatus.FAILED, started=started, clock=clock, error=ExecutionError(code, str(exc)))

    def _invoke_product(self, request, started, clock):
        """Declared argv in a fresh directory; only Host returns the observation.

        This is the existing local process adapter, not an oracle or a sandbox.
        No workspace output is accepted as evidence of this invocation.
        """
        import hashlib, json, shutil
        from cgkn.execution.file_actions import relative_files
        cfg=request.task_context.node_config; spec=dict(cfg['invocation'])
        try:
            declarations=list(self.invocation_specs() or []) if self.invocation_specs else []
            input_content=None
            if 'input_content_sha256' in spec:
                from cgkn.artifacts.evidence_identity import digest
                declared=next((row for row in self.invocation_specs() if row['id']==spec['id']),None) if self.invocation_specs else None
                if declared is None or digest(public_invocation_contract({**declared,'entrypoint':spec['entrypoint']}))!=digest(spec):
                    raise ValueError('operator invocation input identity changed')
                input_content=declared['input_content'].encode('utf-8')
            reads=list(cfg['leaf_contract']['read_scope'])
            from cgkn.execution.file_actions import BoundedFileActions
            if len(reads)>16:raise ValueError('bounded program read set required')
            for name in reads:BoundedFileActions(self.root)._path(name)
            entry=spec['entrypoint']; input_path=spec['input_path']; output=spec['output_name']
            relative_files([entry,output])
            if entry not in reads or input_path not in reads or output in reads:
                raise ValueError('invocation requires disjoint declared inputs and fresh output')
            subjects={name:hashlib.sha256(_within(self.root,name).read_bytes()).hexdigest() for name in reads}
            candidate=invocation_candidate(spec,subjects,declarations)
            with tempfile.TemporaryDirectory(prefix='cgkn-invocation-') as directory:
                root=pathlib.Path(directory)
                for name in reads:
                    dest=root/name;dest.parent.mkdir(parents=True,exist_ok=True)
                    shutil.copyfile(_within(self.root,name),dest)
                if any(hashlib.sha256((root/name).read_bytes()).hexdigest()!=digest for name,digest in subjects.items()):
                    raise ValueError('INVOCATION_SNAPSHOT_CHANGED')
                if input_content is not None:(root/input_path).write_bytes(input_content)
                invocation_subjects={name:hashlib.sha256((root/name).read_bytes()).hexdigest() for name in reads}
                target=root/output;target.parent.mkdir(parents=True,exist_ok=True)
                preserved=b'HOST_EXISTING_OUTPUT_CONTROL' if 0 not in spec['expected_exit_codes'] else None
                if preserved is not None:target.write_bytes(preserved)
                argv=[sys.executable,'-E','-s','-B',entry,*[a.replace('{input}',input_path).replace('{output}',output) for a in spec['argv']]]
                from cgkn.execution.node_effects import guard_effect,child_environment
                guard_effect(request,'EXTERNAL_SUBPROCESS_EFFECT')
                completed=subprocess.run(argv,cwd=root,capture_output=True,text=True,encoding='utf-8',
                    timeout=request.timeout_seconds,shell=False,env=child_environment(),creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                unchanged=all((root/name).is_file() and hashlib.sha256((root/name).read_bytes()).hexdigest()==invocation_subjects[name]
                    and hashlib.sha256(_within(self.root,name).read_bytes()).hexdigest()==digest for name,digest in subjects.items())
                raw=target.read_bytes() if target.is_file() and not target.is_symlink() else None
                if raw is not None and len(raw)>2_000_000:raise ValueError('invocation output exceeds bounded observation size')
                observation={'invocation_id':spec['id'],'specification':dict(spec),'argv':argv,'candidate':candidate,
                    'subjects':subjects,'invocation_input_sha256':invocation_subjects[input_path],'requirement_bindings':dict(cfg.get('requirement_bindings',{})),
                    'output_location':str(target),'attempt_id':request.attempt_id,'returncode':completed.returncode,'inputs_unchanged':unchanged,
                    'fresh_output':raw is not None and preserved is None,'existing_output_preserved':raw==preserved if preserved is not None else None,'output_sha256':hashlib.sha256(raw).hexdigest() if raw is not None else None,
                    'output_text':raw.decode('utf-8') if raw is not None else None,
                    'stdout':completed.stdout[-16000:],'stderr':completed.stderr[-16000:]}
            # Process observation succeeds independently of business validity.
            # The registered oracle interprets errors, absent outputs and content.
            return _result(request,status=BlockStatus.SUCCEEDED,started=started,clock=clock,
                outputs={'product_execution':observation})
        except subprocess.TimeoutExpired as exc:
            return _result(request,status=BlockStatus.TIMED_OUT,started=started,clock=clock,
                error=ExecutionError(ExecutionErrorCode.TIMEOUT,str(exc)),retryable=False)
        except (OSError,ValueError,PermissionError) as exc:
            return _result(request,status=BlockStatus.FAILED,started=started,clock=clock,
                error=ExecutionError(ExecutionErrorCode.CONTRACT_ERROR,str(exc)),retryable=False)


class PythonTestExecutor(CommandExecutor):
    descriptor = ExecutorDescriptor("local.python-test@1", "test", ("*",), ("process.execute", "test.observe"))

    def execute(self, request: BlockExecutionRequest) -> BlockExecutionResult:
        with tempfile.TemporaryDirectory(prefix="cgkn-pycache-") as pycache:
            config = dict(request.task_context.node_config)
            report=pathlib.Path(pycache)/'current-tests.xml'
            config["command"] = [sys.executable, "-m", "pytest", *list(config.get("pytest_args", ["-q"])),
                                 '--rootdir',str(self.root),'--confcutdir',str(self.root),
                                 '-o','junit_family=xunit1','--junitxml',str(report)]
            if config.get('compatibility_test_source'):
                import hashlib
                source=config['compatibility_test_source']
                if hashlib.sha256(_within(self.root,source['path']).read_bytes()).hexdigest()!=source['sha256']:
                    raise ValueError('operator compatibility source changed')
            if config.get('compatibility_test_source') or config.get('isolated_test_configuration'):
                empty_config=pathlib.Path(pycache)/'pytest.ini';empty_config.write_text('[pytest]\n',encoding='utf-8')
                config['command'] += ['--noconftest','-c',str(empty_config)]
            config["environment"] = {"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "PYTHONPYCACHEPREFIX": pycache}
            context = type(request.task_context)(node_goal=request.task_context.node_goal, node_config=config, dependency_results=request.task_context.dependency_results, artifact_refs=request.task_context.artifact_refs, project_constraints=request.task_context.project_constraints, acceptance=request.task_context.acceptance)
            result=super().execute(type(request)(**{**request.__dict__, "task_context": context}))
            from cgkn.execution.test_results import read_pytest_report
            try:observed_root=_within(self.root,str(config.get('cwd','.')))
            except PermissionError:observed_root=self.root
            observation=read_pytest_report(report,observed_root,result.outputs.get('returncode'))
            outputs={**result.outputs,'test_observation':observation}
            if result.succeeded and observation['status']!='PASS':
                return replace(result,status=BlockStatus.FAILED,outputs=outputs,
                    error=ExecutionError(ExecutionErrorCode.INVALID_OUTPUT,'No valid passing tests bound to current candidate',
                                         {'failure_domain':'HARNESS' if observation['status']=='INVALID' else 'BUSINESS','test_observation_status':observation['status']}),retryable=False)
            return replace(result,outputs=outputs)


class LocalActionExecutorAdapter:
    descriptor = ExecutorDescriptor("local.action@1", "local_action_adapter", ("*",), ("filesystem.read", "filesystem.write", "process.execute"))

    def __init__(self, project_root: pathlib.Path | str):
        self.file = FileExecutor(project_root)
        self.command = CommandExecutor(project_root)

    @property
    def candidate_root(self):
        return self.file.root

    def requires_candidate_workspace(self, request):
        return self.file.requires_candidate_workspace(request)

    def in_candidate_workspace(self, directory):
        from copy import copy
        worker=copy(self)
        worker.file=self.file.in_candidate_workspace(directory)
        return worker

    def execute(self, request: BlockExecutionRequest) -> BlockExecutionResult:
        action = str(request.task_context.node_config.get("action", ""))
        if action == "run_command":
            return self.command.execute(request)
        if action in {"write_file", "read_file", "list_files"}:
            return self.file.execute(request)
        now, clock = utc_now(), time.perf_counter()
        return _result(request, status=BlockStatus.FAILED, started=now, clock=clock, error=ExecutionError(ExecutionErrorCode.CONTRACT_ERROR, f"unsupported local action: {action}"))
