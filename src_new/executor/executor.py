from __future__ import annotations
import os
import time

import logging
import traceback
from pathlib import Path
from typing import Any, Dict, List, Union

from .task import StepContext, StepResult, TaskResult, PipelineStep, TaskContext
from .errors import CriticalStepError, PreconditionFailedError, PostconditionFailedError
from .conditions import ConditionSeverity
from ..results.schema import StepStatus
from ..config.loader import RunConfig

# Resume-skip eligibility (F-03-revised, user-approved 2026-10-04):
# ONLY the heavy downstream steps may be skipped, and ONLY when their persisted
# status is exactly "success" (i.e. all their generators/resolvers/molecules
# completed successfully). These steps take their inputs from the loader/analyze
# chain (facade/fragment_store in context + persisted artifacts), never from
# each other's in-memory outputs - verified at pipeline_steps/__init__.py.
# Everything else ALWAYS re-executes: universe/facade are in-memory only, no
# persisted rehydration exists; re-running context-builders is cheap vs the
# compute-heavy resolution steps. 'warning'/'failed'/'pending'/'skipped'
# persisted statuses ALWAYS re-execute (the 2026-10-04 unwrap regression proved
# that skipping predecessors of a rerunning step breaks in-memory invariants).
RESUMABLE_ON_SUCCESS = frozenset({
    "generate_signatures",
    "identify_molecules",
    "verify_results",
})


class PipelineExecutor:
    def __init__(self, steps, results_manager, pipeline_name=None):
        self.steps = steps
        self.results_manager = results_manager
        self.pipeline_name = pipeline_name
    
    def _step_id(self, step) -> str:
        """Get the step/task ID from a step object."""
        return getattr(step, 'id', None) or getattr(step, 'task_id', None) or getattr(step, 'step_id', None)
    
    def run(self, output_directory=None, working_directory=None, input_kind=None, 
            input_files=None, run_metadata=None, run_config: RunConfig = None,
            run_id=None):
        """Execute the pipeline.

        2026-11-23: with `run_id`, a cancel or delete of the run
        (cancellation.py) stops it before the next step, or inside the
        identify stage's searches; the run ends "cancelled" (results.json
        untouched when the run was deleted) and RunCancelled is raised.
        """
        from .. import cancellation
        run_dir = Path(self.results_manager.path).parent
        with cancellation.bind(run_id, run_dir):
            return self._run(output_directory, working_directory, input_kind, input_files,
                             run_metadata, run_config, run_id, run_dir)

    def _run(self, output_directory, working_directory, input_kind, input_files,
             run_metadata, run_config, run_id, run_dir):
        from .. import cancellation
        # Set fallback directories
        if output_directory is None:
            output_directory = Path.cwd()
        else:
            output_directory = Path(output_directory)
        
        if working_directory is None:
            working_directory = Path.cwd()
        else:
            working_directory = Path(working_directory)
        
        # Create output directory if it doesn't exist
        output_directory.mkdir(parents=True, exist_ok=True)
        
        # Normalize input_files dict values to strings
        normalized_input_files = None
        if input_files is not None:
            normalized_input_files = {}
            for k, v in input_files.items():
                if isinstance(v, Path):
                    normalized_input_files[k] = str(v)
                else:
                    normalized_input_files[k] = v
        
        # Build step_definitions from self.steps
        step_definitions = []
        for step in self.steps:
            step_id = self._step_id(step)
            name = getattr(step, 'name', '')
            step_definitions.append({"step_id": step_id, "name": name})
        
        # Call start_run
        self.results_manager.start_run(
            step_definitions=step_definitions,
            metadata=run_metadata or {},
            input_kind=input_kind,
            input_files=normalized_input_files,
            working_directory=str(working_directory),
            output_directory=str(output_directory)
        )
        
        # Set pipeline name if provided
        if self.pipeline_name:
            self.results_manager._payload["pipeline"]["name"] = self.pipeline_name
            self.results_manager._save()
        
        # Record config into results_manager if provided
        if run_config is not None:
            self.results_manager.set_data("config", run_config.to_dict())
        
        # Create TaskContext (which is also a StepContext) with a logger that captures events
        logger = logging.getLogger("base")
        logger.setLevel(logging.DEBUG)  # Allow DEBUG messages to propagate to handlers
        context = TaskContext(
            results=self.results_manager,
            state={},
            working_directory=working_directory,
            output_directory=output_directory,
            logger=logger,
            config=run_config or RunConfig()
        )
        
        # Track critical failures
        failed_critical = False
        failed_at_index = -1
        cancelled = False

        # This run's own service counts (persisted with run_health below).
        try:
            from .. import service_stats
            service_stats.reset_run()
        except Exception:
            pass

        # Set up logging handler to capture log events
        class LogCaptureHandler(logging.Handler):
            def __init__(self, executor_self, context):
                super().__init__()
                self.executor_self = executor_self
                self.context = context
            
            def emit(self, record):
                try:
                    msg = self.format(record)
                    self.executor_self.results_manager.add_event(
                        "log",
                        level=record.levelname,
                        logger=record.name,
                        message=msg,
                        task_id=self.context._current_step_id
                    )
                except Exception:
                    pass
        
        log_handler = LogCaptureHandler(self, context)
        log_handler.setLevel(logging.INFO)
        logger.addHandler(log_handler)
        
        try:
            # Iterate over steps in order
            for i, step in enumerate(self.steps):
                step_id = self._step_id(step)
                # 2026-11-23: a cancelled or deleted run stops before each step
                if cancellation.is_cancelled(run_id, run_dir, fresh=True):
                    raise cancellation.RunCancelled(run_id)
                
                # Restart-resilience (revised F-03 semantics, see RESUMABLE_ON_SUCCESS):
                # skip heavy downstream stages whose persisted status is exactly
                # "success"; context-builders and export always re-execute.
                if os.environ.get("PIPELINE_RESUME_STAGES", "1") != "0":
                    persisted = (
                        (self.results_manager._payload.get("tasks") or {}).get(step_id) or {}
                    ).get("status")
                    if step_id in RESUMABLE_ON_SUCCESS and persisted == "success":
                        logger.info(f"Resume: skipping {step_id} (persisted success)")
                        continue
                
                # If a previous step suffered a critical failure, mark this step as SKIPPED
                if failed_critical:
                    self.results_manager._payload["tasks"][step_id]["status"] = "skipped"
                    self.results_manager._save()
                    continue
                
                # Check skip_if_output_exists
                if getattr(step, 'skip_if_output_exists', False):
                    output_paths = getattr(step, 'output_paths', ())
                    all_exist = True
                    for output_path in output_paths:
                        full_path = output_directory / output_path
                        if not full_path.exists():
                            all_exist = False
                            break
                    
                    if all_exist:
                        # Register each as an artifact
                        for output_path in output_paths:
                            full_path = output_directory / output_path
                            self.results_manager.add_artifact(step_id, full_path, description="Cached output")
                        
                        # Mark step as SKIPPED
                        self.results_manager._payload["tasks"][step_id]["status"] = "skipped"
                        self.results_manager._save()
                        continue
                
                # Start the step
                self.results_manager.start_step(step_id)
                context._current_step_id = step_id
                
                # Record step start event
                self.results_manager.add_event("step_start", task_id=step_id, step_name=getattr(step, 'name', ''))
                
                # Reset step-level tracking
                context._step_warnings = []
                
                # Track warnings for this step
                step_has_warnings = False
                
                # Evaluate preconditions
                preconditions = getattr(step, 'preconditions', ())
                precondition_failed = False
                for cond in preconditions:
                    result = cond(context, None)
                    if not result.passed:
                        # Inject condition_stage into details
                        details_copy = dict(result.details) if result.details else {}
                        details_copy["condition_stage"] = "precondition"
                        
                        if result.severity == ConditionSeverity.CRITICAL:
                            # Record critical error
                            self.results_manager.record_error(
                                code=result.code,
                                message=result.message,
                                step_id=step_id,
                                details=details_copy,
                                critical=True
                            )
                            # Finish step as FAILED
                            self.results_manager.finish_step(
                                step_id=step_id,
                                status=StepStatus.FAILED,
                                summary={},
                                context_keys=list(context.state.keys())
                            )
                            failed_critical = True
                            failed_at_index = i
                            precondition_failed = True
                            raise PreconditionFailedError(result.message)
                        else:
                            # WARNING - record warning and continue
                            self.results_manager.record_warning(
                                code=result.code,
                                message=result.message,
                                step_id=step_id,
                                details=details_copy
                            )
                            step_has_warnings = True
                
                if precondition_failed:
                    continue
                
                # Run handler
                step_result = None
                # Cooperative per-stage time budget (wave-3 stall fix):
                # stages check the deadline inside their natural loops and
                # break early with a 'stage_time_budget' warning instead of
                # holding a worker slot for hours (postmortem: resolver /
                # fetch fan-out parked individual stages for 1-4h+ while the
                # pipeline contract is ~10 min per entry).
                try:
                    from ..pipeline_steps import set_stage_budget
                    set_stage_budget(context, step.id)
                except Exception:
                    pass
                # Service measurements are counted per stage (service_stats).
                try:
                    from .. import service_stats
                    service_stats.set_stage(step.id)
                except Exception:
                    pass
                # W3.3 A.3 (health record): per-stage wall seconds, persisted
                # with the run (pipeline/stage_walls). Additive only.
                _stage_t0 = time.monotonic()
                try:
                    handler = getattr(step, 'handler', None)
                    if handler:
                        step_result = handler(context)
                        if step_result is None:
                            step_result = StepResult()
                except CriticalStepError as e:
                    # Record critical error using e.code and e.details
                    self.results_manager.record_error(
                        code=e.code,
                        message=str(e),
                        step_id=step_id,
                        details=e.details,
                        critical=True
                    )
                    # Finish step as FAILED
                    self.results_manager.finish_step(
                        step_id=step_id,
                        status=StepStatus.FAILED,
                        summary={},
                        context_keys=list(context.state.keys())
                    )
                    failed_critical = True
                    failed_at_index = i
                    raise
                
                except Exception as e:
                    # Log full traceback for debugging
                    logger = logging.getLogger("base")
                    logger.error("Unhandled exception in step %s:\\n%s", step_id, traceback.format_exc())

                    # Record critical error with code "unhandled_exception"
                    self.results_manager.record_error(
                        code="unhandled_exception",
                        message=str(e),
                        step_id=step_id,
                        details={},
                        critical=True,
                        exception_type=type(e).__name__
                    )
                    # Finish step as FAILED
                    self.results_manager.finish_step(
                        step_id=step_id,
                        status=StepStatus.FAILED,
                        summary={},
                        context_keys=list(context.state.keys())
                    )
                    failed_critical = True
                    failed_at_index = i
                    raise
                finally:
                    # W3.3 A.3: wall recorded for success AND failure paths.
                    try:
                        walls = context.state.get("stage_walls")
                        if walls is None:
                            walls = {}
                            context.state["stage_walls"] = walls
                        walls[step_id] = round(time.monotonic() - _stage_t0, 3)
                    except Exception:
                        pass

                # Apply context_updates to context.state
                if step_result and hasattr(step_result, 'context_updates'):
                    for key, value in step_result.context_updates.items():
                        context.state[key] = value
                
                # Evaluate postconditions
                postconditions = getattr(step, 'postconditions', ())
                postcondition_failed = False
                for cond in postconditions:
                    result = cond(context, step_result)
                    if not result.passed:
                        # Inject condition_stage into details
                        details_copy = dict(result.details) if result.details else {}
                        details_copy["condition_stage"] = "postcondition"
                        
                        if result.severity == ConditionSeverity.CRITICAL:
                            # Record critical error
                            self.results_manager.record_error(
                                code=result.code,
                                message=result.message,
                                step_id=step_id,
                                details=details_copy,
                                critical=True
                            )
                            # Finish step as FAILED
                            self.results_manager.finish_step(
                                step_id=step_id,
                                status=StepStatus.FAILED,
                                summary=step_result.summary if step_result else {},
                                context_keys=list(context.state.keys())
                            )
                            failed_critical = True
                            failed_at_index = i
                            postcondition_failed = True
                            raise PostconditionFailedError(result.message)
                        else:
                            # WARNING - record warning and continue
                            self.results_manager.record_warning(
                                code=result.code,
                                message=result.message,
                                step_id=step_id,
                                details=details_copy
                            )
                            step_has_warnings = True
                
                if postcondition_failed:
                    continue
                
                # Determine final status
                final_status = StepStatus.SUCCESS
                has_real = step_has_warnings or any(
                    len(w) < 4 or w[3] != "info" for w in context._step_warnings)
                if has_real:
                    final_status = StepStatus.WARNING
                
                # Auto-register artifacts for any existing files in step.output_paths
                output_paths = getattr(step, 'output_paths', ())
                for output_path in output_paths:
                    full_path = output_directory / output_path
                    if full_path.exists():
                        # Check if already registered
                        task_artifacts = self.results_manager._payload["tasks"].get(step_id, {}).get("artifacts", [])
                        already_registered = False
                        for artifact_key in task_artifacts:
                            artifact = self.results_manager._payload["artifacts"].get(artifact_key, {})
                            if artifact.get("path") == str(full_path):
                                already_registered = True
                                break
                        
                        if not already_registered:
                            self.results_manager.add_artifact(step_id, full_path, description="Output file")
                
                # Record step finish event
                self.results_manager.add_event("step_finish", task_id=step_id, status=final_status.value if isinstance(final_status, StepStatus) else final_status)
                
                # Finish the step
                self.results_manager.finish_step(
                    step_id=step_id,
                    status=final_status,
                    summary=step_result.summary if step_result else {},
                    context_keys=list(context.state.keys())
                )
        
        except cancellation.RunCancelled:
            cancelled = True
            raise
        finally:
            logger.removeHandler(log_handler)

            # W3.3 A.3 (health record): additive run metadata — per-stage
            # wall seconds accumulated per step above, plus the worker pod
            # name, so every results.json is self-describing for fleet
            # diagnostics (cold-cache / per-service failure attribution).
            # Persisted under data/run_health (set_data writes the *data*
            # branch, not the pipeline branch).
            try:
                walls = context.state.get("stage_walls")
                if walls:
                    self.results_manager.set_data("run_health/stage_walls",
                                                  dict(walls))
                pod = os.environ.get("HOSTNAME")
                if pod:
                    self.results_manager.set_data("run_health/pod", pod)
                from .. import service_stats
                calls = service_stats.run_summary()
                if calls:
                    self.results_manager.set_data("run_health/service_calls", calls)
                from ..identification.resolvers import blast_service_client
                if blast_service_client.routes:
                    self.results_manager.set_data("run_health/blast_routes",
                                                  dict(blast_service_client.routes))
            except Exception:
                pass

            # 2026-11-23: cancelled (also when the last step finished after the
            # cancel): no retry, no success/failed; a deleted run is not
            # written at all (ResultsManager skips a vanished results.json).
            if cancelled or cancellation.is_cancelled(run_id, run_dir, fresh=True):
                logger.warning("Run %s was cancelled; stopping", run_id)
                tasks = self.results_manager._payload.get("tasks") or {}
                for step in self.steps:
                    entry = tasks.get(self._step_id(step))
                    if isinstance(entry, dict) and entry.get("status") in ("pending", "running", None):
                        entry["status"] = "skipped"
                self.results_manager.add_event("run_cancelled", task_id=context._current_step_id)
                self.results_manager.finish_run("cancelled")
                if not cancelled:
                    raise cancellation.RunCancelled(run_id)
            else:
                # Mark remaining tasks as skipped if there was a critical failure
                if failed_critical and failed_at_index >= 0:
                    for i in range(failed_at_index + 1, len(self.steps)):
                        step = self.steps[i]
                        step_id = self._step_id(step)
                        if step_id in self.results_manager._payload["tasks"]:
                            self.results_manager._payload["tasks"][step_id]["status"] = "skipped"
            
                # Set pipeline final status and timestamp. An incomplete run on a
                # queue with automatic retries waits for its next attempt instead
                # (retries.py; the reaper re-queues it under the same run id).
                retry = None
                if not failed_critical:
                    try:
                        from .. import retries
                        retry = retries.plan(self.results_manager._payload, "incomplete")
                        if retry:
                            retries.schedule(self.results_manager._payload, retry)
                            self.results_manager._save()
                    except Exception:
                        retry = None
                kept = None
                if failed_critical:
                    # 2026-11-28 (F4): a failed last attempt keeps the results
                    # of an earlier attempt that ran to the end
                    try:
                        from .. import retries
                        kept = retries.kept_attempt(
                            self.results_manager.path.parent,
                            self.results_manager._payload.get("pipeline") or {}, "failed")
                    except Exception:
                        kept = None
                if kept:
                    self.results_manager._payload = kept
                    self.results_manager.finish_run("success")
                elif not retry:
                    self.results_manager.finish_run("failed" if failed_critical else "success")
        
        return context
