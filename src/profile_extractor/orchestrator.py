"""Coordinate spreadsheet input, API lookups and output reports."""

import concurrent.futures
import hashlib
import json
import random
import re
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar

from profile_extractor.config import ExtractorConfig
from profile_extractor.fetcher import FakeFetcher, Fetcher
from profile_extractor.fetcher.pdl_fetcher import PDL_OUTPUT_DIR, PDLFetcher, ProviderRunStopped
from profile_extractor.logging_setup import get_logger
from profile_extractor.models import (
    PROVIDER_STOP_REASONS,
    Reason,
    RunSummary,
    Status,
    UnreachableRecord,
)
from profile_extractor.reader import InputRow, read_profile_urls
from profile_extractor.writer import (
    profile_filename_stem,
    write_profile_json,
    write_run_summary,
    write_unreachable_report,
)

T = TypeVar("T")


def partition_workload(items: Sequence[T], num_workers: int) -> list[list[T]]:
    """Partition items across num_workers using fair base + remainder division.

    The first remainder items are distributed to earlier workers so no items are dropped.
    Example: 13 items across 3 workers -> [5, 4, 4]
    """
    if not items:
        return []
    if num_workers <= 1:
        return [list(items)]
    k = min(num_workers, len(items))
    base = len(items) // k
    rem = len(items) % k
    partitions: list[list[T]] = []
    start = 0
    for i in range(k):
        size = base + (1 if i < rem else 0)
        partitions.append(list(items[start : start + size]))
        start += size
    return partitions


@dataclass
class WorkerResult:
    """Outcome aggregated from a single worker partition execution."""

    ok_count: int = 0
    unreachable_count: int = 0
    unreachable_by_reason: dict[str, int] = field(default_factory=dict)
    unreachable_records: list[UnreachableRecord] = field(default_factory=list)
    completed_rows: int = 0
    not_processed_count: int = 0
    stop_triggered: bool = False
    interrupted: bool = False


PLACEHOLDER_REGEX = re.compile(
    r"^[\s\-_—–\.\?\!/\\\|\*#]+$"
    r"|^(?:n/a|na|none|null|nil|undefined|unknown|not provided"
    r"|not specified|\(empty\)|no headline)$",
    re.IGNORECASE,
)


def _is_placeholder_value(text: str | None) -> bool:
    """Return True if the text represents a placeholder rather than usable content."""
    if not text:
        return True
    stripped = text.strip()
    if not stripped:
        return True
    return bool(PLACEHOLDER_REGEX.match(stripped))


def _recalculate_missing_fields(doc: Any, important_fields: list[str]) -> None:
    profile_data = doc.profile.model_dump(exclude_none=True)
    missing: list[str] = []
    for key in important_fields:
        if key == "about" and getattr(doc.meta, "api_type", None) in {"coresignal_base", "pdl"}:
            continue
        value = profile_data.get(key)
        if value is None or (isinstance(value, list) and not value):
            missing.append(key)
        elif isinstance(value, str) and _is_placeholder_value(value):
            missing.append(key)
    doc.meta.missing_fields = missing


def _process_candidate_batch(
    rows: Sequence[InputRow],
    config: ExtractorConfig,
    fetcher: Fetcher,
    filename_stems: dict[int, str],
    profiles_dir: Path,
    sleep_fn: Callable[[float], None],
    worker_idx: int = 0,
    total_workers: int = 1,
    stop_event: threading.Event | None = None,
) -> WorkerResult:
    """Execute sequential extraction loop for one worker partition of candidate rows."""
    logger = get_logger()
    res = WorkerResult()
    num_rows = len(rows)
    prefix = f"[Worker {worker_idx + 1}] " if total_workers > 1 else ""

    try:
        for idx, row in enumerate(rows):
            if (stop_event and stop_event.is_set()) or res.stop_triggered:
                res.not_processed_count += 1
                logger.info("%sRow %d: skipped (run stopped)", prefix, row.row_number)
                continue

            slug = row.slug or ""
            url = row.normalized or ""

            logger.info(
                "%sRow %d: visiting candidate profile (%d of %d)...",
                prefix,
                row.row_number,
                idx + 1,
                num_rows,
            )
            logger.debug("%sRow %d: candidate slug '%s'", prefix, row.row_number, slug)

            try:
                fetch_res = fetcher.fetch(url)

                if fetch_res.status == Status.OK:
                    doc = fetch_res.document
                    if doc is None:
                        raise ValueError("Successful API result missing profile document")
                    _recalculate_missing_fields(doc, config.important_fields)
                    if doc.meta.status == Status.OK:
                        write_profile_json(doc, profiles_dir, filename_stems.get(row.row_number))
                        res.ok_count += 1
                        logger.info("%sRow %d: ok", prefix, row.row_number)

                    else:
                        _remove_stale_unreachable_json(
                            profiles_dir, filename_stems.get(row.row_number) or slug
                        )
                        reason = doc.meta.reason or Reason.PARSE_FAILED
                        res.unreachable_count += 1
                        res.unreachable_by_reason[reason.value] = (
                            res.unreachable_by_reason.get(reason.value, 0) + 1
                        )
                        res.unreachable_records.append(
                            UnreachableRecord(
                                input_row=row.row_number,
                                url_as_given=row.raw,
                                slug=slug,
                                reason=reason,
                                detail="Parse completed without extracting candidate name/headline",
                            )
                        )
                        logger.info(
                            "%sRow %d: unreachable (%s)", prefix, row.row_number, reason.value
                        )

                else:
                    retained = _remove_stale_unreachable_json(
                        profiles_dir, filename_stems.get(row.row_number) or slug
                    )
                    detail = fetch_res.detail
                    if retained and getattr(fetcher, "profile_suffix", "") == "_CoreSignal_API":
                        note = "Previous successful JSON retained (not refreshed)."
                        detail = f"{detail} {note}" if detail else note
                    reason = fetch_res.reason or Reason.UNEXPECTED_ERROR
                    res.unreachable_count += 1
                    res.unreachable_by_reason[reason.value] = (
                        res.unreachable_by_reason.get(reason.value, 0) + 1
                    )
                    res.unreachable_records.append(
                        UnreachableRecord(
                            input_row=row.row_number,
                            url_as_given=row.raw,
                            slug=slug,
                            reason=reason,
                            detail=detail,
                        )
                    )
                    logger.info("%sRow %d: unreachable (%s)", prefix, row.row_number, reason.value)

                    if reason in PROVIDER_STOP_REASONS:
                        logger.error("%sRow %d: %s", prefix, row.row_number, fetch_res.detail)
                        res.stop_triggered = True
                        if stop_event is not None:
                            stop_event.set()

                    if config.stop_on_block and reason == Reason.BLOCKED:
                        logger.warning(
                            "%sRow %d: Block detected! Halting run as stop_on_block=True",
                            prefix,
                            row.row_number,
                        )
                        res.stop_triggered = True
                        if stop_event is not None:
                            stop_event.set()

            except ProviderRunStopped:
                res.not_processed_count += 1
                res.stop_triggered = True
                if stop_event is not None:
                    stop_event.set()
                continue
            except Exception as row_exc:
                _remove_stale_unreachable_json(
                    profiles_dir, filename_stems.get(row.row_number) or slug
                )
                logger.error(
                    "%sRow %d: unexpected error during processing: %s",
                    prefix,
                    row.row_number,
                    row_exc,
                )
                reason = Reason.UNEXPECTED_ERROR
                res.unreachable_count += 1
                res.unreachable_by_reason[reason.value] = (
                    res.unreachable_by_reason.get(reason.value, 0) + 1
                )
                res.unreachable_records.append(
                    UnreachableRecord(
                        input_row=row.row_number,
                        url_as_given=row.raw,
                        slug=slug,
                        reason=reason,
                        detail=str(row_exc),
                    )
                )

            res.completed_rows += 1

            if (
                idx < num_rows - 1
                and not res.stop_triggered
                and not (stop_event and stop_event.is_set())
            ):
                delay = random.uniform(config.delay_seconds_min, config.delay_seconds_max)
                logger.info(
                    "%sApplying polite delay of %.1fs before next profile...", prefix, delay
                )
                sleep_fn(delay)
    except KeyboardInterrupt:
        res.interrupted = True
        logger.warning(
            "\n[!] Execution interrupted (Ctrl+C). Preserving extracted profiles & reports..."
        )

    return res


def _remove_stale_unreachable_json(profiles_dir: Path, stem: str | None) -> bool:
    """Remove obsolete failure stubs and report whether a successful JSON remains."""
    if not stem:
        return False
    candidate_path = profiles_dir / f"{stem}.json"
    if not candidate_path.is_file():
        return False
    try:
        payload = json.loads(candidate_path.read_text(encoding="utf-8"))
        status = payload.get("meta", {}).get("status")
        if status == "ok":
            return True
        if status == "unreachable":
            candidate_path.unlink(missing_ok=True)
    except Exception:
        pass
    return False


def run_pipeline(
    config: ExtractorConfig,
    fetcher: Fetcher,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> RunSummary:
    """Execute the end-to-end extraction pipeline.

    Parameters:
        config: ExtractorConfig containing paths, timeouts, and delay bounds.
        fetcher: Concrete Fetcher implementation (PDLFetcher or FakeFetcher).
        sleep_fn: Injected sleep function (time.sleep in prod, mock in tests).

    Returns:
        RunSummary object with fully reconciled audit statistics.
    """
    logger = get_logger()
    if isinstance(fetcher, PDLFetcher):
        config = config.model_copy(update={"output_dir": Path(PDL_OUTPUT_DIR)})
    start_time = datetime.now(UTC)
    started_at_str = start_time.isoformat().replace("+00:00", "Z")
    logger.info("Starting pipeline run on %s", config.input_file)

    # --------------------------------------------------------------------------
    # 1. Read Input Spreadsheet
    # --------------------------------------------------------------------------
    try:
        read_result = read_profile_urls(config.input_file)
    except Exception as e:
        logger.error("Failed to read input spreadsheet: %s", e)
        fetcher.close()
        raise

    all_rows = read_result.rows

    # Apply max_profiles limit if configured; rows beyond the cap are counted
    # explicitly as not processed so the summary always reconciles.
    skipped_by_limit = 0
    if config.max_profiles and config.max_profiles > 0:
        valid_count = 0
        capped_rows = []
        for r in all_rows:
            if r.normalized:
                if valid_count < config.max_profiles:
                    capped_rows.append(r)
                    valid_count += 1
                else:
                    skipped_by_limit += 1
            else:
                capped_rows.append(r)
        candidate_rows = capped_rows
    else:
        candidate_rows = all_rows

    valid_rows = [r for r in candidate_rows if r.normalized and r.slug]
    invalid_rows = [r for r in candidate_rows if not r.normalized]

    ok_count = 0
    unreachable_count = 0
    unreachable_by_reason: dict[str, int] = {}
    not_processed_count = skipped_by_limit
    if skipped_by_limit:
        logger.info(
            "%d valid row(s) not processed due to max_profiles=%d",
            skipped_by_limit,
            config.max_profiles,
        )
    unreachable_records: list[UnreachableRecord] = []

    # Assign one canonical, collision-free filename per valid row. The same stem is
    # used for writing and for stale-file reconciliation.
    filename_stems: dict[int, str] = {}
    suffix = getattr(fetcher, "profile_suffix", "")
    used_stems: set[str] = set()
    for r in valid_rows:
        stem = profile_filename_stem(r.slug or "", r.normalized or "")
        if stem.lower() in used_stems:
            digest = hashlib.sha256((r.slug or "").encode("utf-8")).hexdigest()[:8]
            stem = f"{stem}-{digest}"
            logger.warning(
                "Row %d: filename collision after sanitizing; saving as %s.json",
                r.row_number,
                stem + suffix,
            )
        used_stems.add(stem.lower())
        filename_stems[r.row_number] = stem + suffix

    # --------------------------------------------------------------------------
    # 2. Record Malformed / Invalid URLs Immediately
    # Invalid URLs appear in unreachable_profiles.xlsx without creating JSON files
    # --------------------------------------------------------------------------
    for inv in invalid_rows:
        unreachable_count += 1
        unreachable_by_reason[Reason.INVALID_URL.value] = (
            unreachable_by_reason.get(Reason.INVALID_URL.value, 0) + 1
        )
        unreachable_records.append(
            UnreachableRecord(
                input_row=inv.row_number,
                url_as_given=inv.raw,
                slug=None,
                reason=Reason.INVALID_URL,
                detail="Malformed or unsupported URL",
            )
        )
        logger.info("Row %d: unreachable (invalid_url)", inv.row_number)

    num_valid = len(valid_rows)
    stop_triggered = False

    # --------------------------------------------------------------------------
    # 3. Prepare Clean Output Directory
    # Ensure output profiles directory exists without prematurely deleting prior data
    # --------------------------------------------------------------------------
    profiles_dir = config.output_dir / "profiles"
    profiles_dir.mkdir(parents=True, exist_ok=True)

    # --------------------------------------------------------------------------
    # 4. Processing Across Valid Candidate Rows (Single or Multi-Worker)
    # --------------------------------------------------------------------------
    interrupted = False
    completed_rows = 0
    try:
        if config.workers <= 1 or num_valid <= 1:
            worker_res = _process_candidate_batch(
                rows=valid_rows,
                config=config,
                fetcher=fetcher,
                filename_stems=filename_stems,
                profiles_dir=profiles_dir,
                sleep_fn=sleep_fn,
                worker_idx=0,
                total_workers=1,
            )
            ok_count += worker_res.ok_count
            unreachable_count += worker_res.unreachable_count
            for r_k, r_c in worker_res.unreachable_by_reason.items():
                unreachable_by_reason[r_k] = unreachable_by_reason.get(r_k, 0) + r_c
            unreachable_records.extend(worker_res.unreachable_records)
            completed_rows += worker_res.completed_rows
            not_processed_count += worker_res.not_processed_count
            if worker_res.stop_triggered:
                stop_triggered = True
            if worker_res.interrupted:
                interrupted = True
                not_processed_count = skipped_by_limit + (num_valid - completed_rows)
        else:
            partitions = partition_workload(valid_rows, config.workers)
            actual_workers = len(partitions)
            logger.info(
                "Spawning %d parallel workers across %d candidate rows (%s)...",
                actual_workers,
                num_valid,
                ", ".join(f"Worker {i + 1}: {len(p)} rows" for i, p in enumerate(partitions)),
            )
            stop_event = threading.Event()

            def _worker_task(w_idx: int, p_rows: list[InputRow]) -> WorkerResult:
                if isinstance(fetcher, FakeFetcher):
                    w_fetcher = FakeFetcher(
                        outcomes=dict(fetcher.outcomes),
                        default_status=fetcher.default_status,
                    )
                else:
                    w_fetcher = fetcher

                try:
                    return _process_candidate_batch(
                        rows=p_rows,
                        config=config,
                        fetcher=w_fetcher,
                        filename_stems=filename_stems,
                        profiles_dir=profiles_dir,
                        sleep_fn=sleep_fn,
                        worker_idx=w_idx,
                        total_workers=actual_workers,
                        stop_event=stop_event,
                    )
                finally:
                    if w_fetcher is not fetcher:
                        try:
                            w_fetcher.close()
                        except Exception:
                            pass

            with concurrent.futures.ThreadPoolExecutor(max_workers=actual_workers) as executor:
                futures = [
                    executor.submit(_worker_task, idx, part) for idx, part in enumerate(partitions)
                ]
                results = [f.result() for f in futures]

            for res in results:
                ok_count += res.ok_count
                unreachable_count += res.unreachable_count
                for r_k, r_c in res.unreachable_by_reason.items():
                    unreachable_by_reason[r_k] = unreachable_by_reason.get(r_k, 0) + r_c
                unreachable_records.extend(res.unreachable_records)
                completed_rows += res.completed_rows
                not_processed_count += res.not_processed_count
                if res.stop_triggered:
                    stop_triggered = True
                if res.interrupted:
                    interrupted = True

            if interrupted:
                not_processed_count = skipped_by_limit + (num_valid - completed_rows)

            unreachable_records.sort(key=lambda rec: rec.input_row)

    except KeyboardInterrupt:
        interrupted = True
        # Rows never completed (including the one in progress) are not processed;
        # rows already counted as skipped after a block are not double-counted.
        not_processed_count = skipped_by_limit + (num_valid - completed_rows)
        logger.warning(
            "\n[!] Execution interrupted (Ctrl+C). Preserving extracted profiles and reports..."
        )
    finally:
        # Release provider resources
        fetcher.close()

    # --------------------------------------------------------------------------
    # 5. Stale Profile Reconciliation (opt-in only) & Audit Reports
    # --------------------------------------------------------------------------
    # Destructive cleanup never runs by default. With prune_stale enabled it runs only
    # after an uninterrupted, unblocked run that processed at least one valid profile.
    run_complete = (
        not interrupted
        and not stop_triggered
        and num_valid > 0
        and completed_rows == num_valid
        and skipped_by_limit == 0
    )
    if getattr(config, "prune_stale", False):
        if run_complete:
            keep_stems = {stem.lower() for stem in filename_stems.values()}
            for existing_json in profiles_dir.glob("*.json"):
                if existing_json.stem.lower() not in keep_stems:
                    try:
                        existing_json.unlink()
                        logger.info("Pruned stale profile file: %s", existing_json.name)
                    except OSError:
                        pass
        else:
            logger.warning(
                "Skipping stale-file pruning: run was empty, interrupted, or stopped early."
            )

    if unreachable_records:
        write_unreachable_report(unreachable_records, config.output_dir)
    else:
        # Delete stale unreachable report from previous runs so successful runs show clean state
        stale_report = Path(config.output_dir) / "unreachable_profiles.xlsx"
        try:
            stale_report.unlink(missing_ok=True)
        except PermissionError:
            logger.warning(
                "Stale %s is open in another program and could not be removed.",
                stale_report.name,
            )

    end_time = datetime.now(UTC)
    finished_at_str = end_time.isoformat().replace("+00:00", "Z")
    duration = (end_time - start_time).total_seconds()

    unreachable_by_status: dict[str, int] = {}
    for rec in unreachable_records:
        unreachable_by_status[rec.status] = unreachable_by_status.get(rec.status, 0) + 1
    genuinely_missing_count = unreachable_by_status.get("genuinely_missing", 0)

    summary = RunSummary(
        started_at=started_at_str,
        finished_at=finished_at_str,
        duration_seconds=round(duration, 2),
        rows_read=read_result.rows_read,
        rows_valid=read_result.rows_valid,
        rows_invalid=read_result.rows_invalid,
        duplicates_skipped=read_result.duplicates_skipped,
        ok_count=ok_count,
        unreachable_count=unreachable_count,
        genuinely_missing_count=genuinely_missing_count,
        unreachable_by_reason=unreachable_by_reason,
        unreachable_by_status=unreachable_by_status,
        not_processed_count=not_processed_count,
        output_dir=str(config.output_dir),
    )

    write_run_summary(summary, config.output_dir)
    logger.info(
        "Run completed in %.2fs: %d ok, %d unreachable, %d not processed",
        duration,
        ok_count,
        unreachable_count,
        not_processed_count,
    )
    return summary
