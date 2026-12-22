"""Sanitized artifact storage, 7-day retention cleanup, and export preview."""

from __future__ import annotations

import json
import shutil
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from PIL import Image

from app.config import DEFAULT_RETENTION_DAYS, ensure_app_data_dir, get_runs_dir
from app.models import RunRecord, StepRecord
from app.redaction import redact_secrets


class ArtifactStore:
    """Manages sanitized run records under user app data with opt-in image saving."""

    def __init__(
        self,
        runs_dir: Path | None = None,
        retention_days: int = DEFAULT_RETENTION_DAYS,
    ) -> None:
        self._runs_dir = runs_dir
        self.retention_days = retention_days
        self._memory_runs: dict[str, RunRecord] = {}
        self._memory_images: dict[str, Image.Image] = {}

    @property
    def runs_dir(self) -> Path:
        if self._runs_dir is not None:
            return self._runs_dir
        return get_runs_dir()

    def ensure_storage(self) -> Path:
        if self._runs_dir is not None:
            self._runs_dir.mkdir(parents=True, exist_ok=True)
            return self._runs_dir
        return ensure_app_data_dir()

    def check_storage_writable(self) -> tuple[bool, str]:
        try:
            root = self.ensure_storage()
            probe = root / ".write_probe"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
            return True, f"Storage writable; {self.retention_days}-day automatic cleanup active."
        except Exception as exc:
            return False, f"Storage not writable ({type(exc).__name__}); artifacts kept in memory only."

    def cleanup_expired(self, *, now: float | None = None) -> int:
        """Delete persisted run folders older than retention_days. Returns deleted count."""
        root = self.runs_dir
        if not root.exists():
            return 0
        cutoff = (time.time() if now is None else now) - (self.retention_days * 86400)
        removed = 0
        for child in root.iterdir():
            if not child.is_dir():
                continue
            try:
                mtime = child.stat().st_mtime
                if mtime < cutoff:
                    shutil.rmtree(child)
                    self._memory_runs.pop(child.name, None)
                    removed += 1
            except Exception:
                continue
        return removed

    def save_run(self, run: RunRecord) -> None:
        """Save a sanitized run record (never includes API keys or raw typed values)."""
        sanitized = self._sanitize_run(run)
        self._memory_runs[sanitized.run_id] = sanitized
        try:
            run_folder = self.ensure_storage() / sanitized.run_id
            run_folder.mkdir(parents=True, exist_ok=True)
            (run_folder / "run.json").write_text(
                json.dumps(asdict(sanitized), indent=2),
                encoding="utf-8",
            )
        except Exception:
            # Keep in memory if disk write fails
            pass

    def save_step_image(
        self,
        run: RunRecord,
        step_index: int,
        kind: str,
        redacted_image: Image.Image,
    ) -> str | None:
        """Store a redacted before/after image in memory and persist ONLY if opted in."""
        rel_name = f"step_{step_index:02d}_{kind}_redacted.png"
        mem_key = f"{run.run_id}/{rel_name}"
        self._memory_images[mem_key] = redacted_image.convert("RGB").copy()

        if not run.save_images_opted_in:
            return rel_name  # Available for in-session preview only

        try:
            run_folder = self.ensure_storage() / run.run_id
            run_folder.mkdir(parents=True, exist_ok=True)
            redacted_image.convert("RGB").save(run_folder / rel_name, format="PNG")
            return rel_name
        except Exception:
            return rel_name

    def load_step_image(self, run_id: str, rel_name: str | None) -> Image.Image | None:
        if not rel_name:
            return None
        mem_key = f"{run_id}/{rel_name}"
        if mem_key in self._memory_images:
            return self._memory_images[mem_key]
        path = self.runs_dir / run_id / rel_name
        if path.exists():
            try:
                return Image.open(path).convert("RGB")
            except Exception:
                return None
        return None

    def list_runs(self) -> list[RunRecord]:
        """Return all known runs (disk + memory), newest first."""
        merged: dict[str, RunRecord] = dict(self._memory_runs)
        root = self.runs_dir
        if root.exists():
            for child in root.iterdir():
                if not child.is_dir():
                    continue
                meta = child / "run.json"
                if meta.exists() and child.name not in merged:
                    try:
                        data = json.loads(meta.read_text(encoding="utf-8"))
                        steps = [StepRecord(**s) for s in data.pop("steps", [])]
                        merged[child.name] = RunRecord(**data, steps=steps)
                    except Exception:
                        continue
        return sorted(merged.values(), key=lambda r: r.started_at, reverse=True)

    def get_run(self, run_id: str) -> RunRecord | None:
        for r in self.list_runs():
            if r.run_id == run_id:
                return r
        return None

    def delete_run(self, run_id: str) -> bool:
        self._memory_runs.pop(run_id, None)
        for k in [k for k in self._memory_images if k.startswith(f"{run_id}/")]:
            self._memory_images.pop(k, None)
        folder = self.runs_dir / run_id
        if folder.exists():
            shutil.rmtree(folder, ignore_errors=True)
            return True
        return True

    def clear_history(self) -> None:
        self._memory_runs.clear()
        self._memory_images.clear()
        root = self.runs_dir
        if root.exists():
            for child in root.iterdir():
                if child.is_dir():
                    shutil.rmtree(child, ignore_errors=True)

    def build_export_payload(
        self,
        run: RunRecord,
        *,
        fmt: str,
        include_images: bool = False,
    ) -> dict[str, Any]:
        """Build an exact preview of what a local export will write."""
        sanitized = self._sanitize_run(run)
        images_included: list[str] = []
        if include_images:
            for s in sanitized.steps:
                for rel in (s.before_image_rel, s.after_image_rel):
                    if rel and self.load_step_image(sanitized.run_id, rel) is not None:
                        images_included.append(rel)

        if fmt == "json":
            content = json.dumps(asdict(sanitized), indent=2)
            ext = "json"
        else:
            lines = [
                f"# Run Report — {sanitized.run_id}",
                "",
                f"- **Task**: {sanitized.task}",
                f"- **Model ID**: `{sanitized.model_id}`",
                f"- **Target**: {sanitized.target_label}",
                f"- **Started**: {sanitized.started_at}",
                f"- **Ended**: {sanitized.ended_at or 'in progress'}",
                f"- **Stop Reason**: {sanitized.stop_reason or 'n/a'}",
                f"- **Images Persisted**: {'yes (opt-in, redacted)' if sanitized.save_images_opted_in else 'no (memory-only)'}",
                "",
                "## Steps",
                "",
            ]
            for s in sanitized.steps:
                lines.append(f"### Step {s.step_index}: `{s.action_type}` on {s.target}")
                lines.append(f"- **Timestamp**: {s.timestamp}")
                lines.append(f"- **Reason**: {s.reason}")
                lines.append(f"- **Expected Change**: {s.expected_change}")
                lines.append(f"- **Sanitized Payload**: `{json.dumps(s.sanitized_payload)}`")
                lines.append(f"- **Approval**: `{s.approval_decision}`")
                lines.append(f"- **Verification**: `{s.verification_status}` — {s.verification_evidence}")
                if include_images and (s.before_image_rel or s.after_image_rel):
                    lines.append(f"- **Exported Images**: {s.before_image_rel or 'none'}, {s.after_image_rel or 'none'}")
                lines.append("")
            content = "\n".join(lines)
            ext = "md"

        return {
            "filename": f"run_{sanitized.run_id}.{ext}",
            "format": ext,
            "content": content,
            "images": images_included,
        }

    def export_run(
        self,
        run: RunRecord,
        dest_dir: Path,
        *,
        fmt: str,
        include_images: bool = False,
    ) -> list[Path]:
        payload = self.build_export_payload(run, fmt=fmt, include_images=include_images)
        dest_dir.mkdir(parents=True, exist_ok=True)
        written: list[Path] = []
        main_file = dest_dir / payload["filename"]
        main_file.write_text(payload["content"], encoding="utf-8")
        written.append(main_file)

        if include_images:
            for rel in payload["images"]:
                img = self.load_step_image(run.run_id, rel)
                if img is not None:
                    out = dest_dir / f"{run.run_id}_{rel}"
                    img.save(out, format="PNG")
                    written.append(out)
        return written

    @staticmethod
    def _sanitize_run(run: RunRecord) -> RunRecord:
        safe_steps = [
            StepRecord(
                step_index=s.step_index,
                timestamp=s.timestamp,
                action_type=s.action_type,
                target=redact_secrets(s.target),
                expected_change=redact_secrets(s.expected_change),
                reason=redact_secrets(s.reason),
                sanitized_payload={
                    k: redact_secrets(v) if isinstance(v, str) else v
                    for k, v in s.sanitized_payload.items()
                },
                approval_decision=s.approval_decision,
                verification_status=s.verification_status,
                verification_evidence=redact_secrets(s.verification_evidence),
                before_image_rel=s.before_image_rel,
                after_image_rel=s.after_image_rel,
            )
            for s in run.steps
        ]
        return RunRecord(
            run_id=run.run_id,
            task=redact_secrets(run.task),
            model_id=run.model_id,
            target_label=redact_secrets(run.target_label),
            started_at=run.started_at,
            ended_at=run.ended_at,
            stop_reason=redact_secrets(run.stop_reason),
            save_images_opted_in=run.save_images_opted_in,
            steps=safe_steps,
        )
