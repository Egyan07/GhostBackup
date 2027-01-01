"""
reporter.py — GhostBackup Reporter

Manages in-process alerts (AlertManager), desktop notification forwarding
to the Electron main process, and email delivery via SMTP for backup run
summaries and failure notifications.
"""

import asyncio
import base64
import html as _html
import logging
import os
import smtplib
import ssl
import threading
from collections import deque
from datetime import datetime, timezone
from functools import lru_cache
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Callable, Coroutine, Literal, Optional

from config import ConfigManager
from utils import fmt_bytes as _fmt_bytes

logger = logging.getLogger("reporter")

REPORT_DIR = Path(os.getenv("GHOSTBACKUP_REPORT_DIR", str(Path(__file__).parent / "reports")))

# Print-first report: white page, Archivo type, hairline rules, stamp red accent.
_HEALTH_REPORT_CSS = """
*{box-sizing:border-box;-webkit-print-color-adjust:exact;print-color-adjust:exact}
@page{size:A4;margin:15mm 15mm 14mm}
html,body{margin:0;padding:0;background:#ffffff}
body{font-family:"Archivo","Segoe UI",system-ui,sans-serif;font-size:11px;line-height:1.5;color:#16201c;font-variant-numeric:tabular-nums;-webkit-font-smoothing:antialiased}
.mono{font-family:"IBM Plex Mono",ui-monospace,Consolas,monospace;font-variant-numeric:tabular-nums}
.top{display:flex;align-items:center;justify-content:space-between;gap:16px;padding-bottom:10px;border-bottom:1px solid #16201c}
.brand{display:flex;align-items:center;gap:8px}
.mark{color:#16201c;flex-shrink:0}
.brand-name{font-size:15px;font-weight:600;letter-spacing:-0.015em;color:#16201c}
.top-meta{text-align:right;font-size:9.5px;color:#6b776f;line-height:1.65}
.top-meta .ver{color:#16201c}
.head{margin-top:22px;break-after:avoid}
.eyebrow{font-size:9.5px;font-weight:600;letter-spacing:0.14em;text-transform:uppercase;color:#9b2d26}
h1{margin:5px 0 0;font-size:29px;font-weight:600;letter-spacing:-0.025em;line-height:1.1;color:#16201c}
.status-line{display:flex;align-items:baseline;flex-wrap:wrap;gap:8px;margin-top:11px;font-size:11.5px;color:#54615b}
.status-dot{width:7px;height:7px;border-radius:50%;flex-shrink:0;align-self:center}
.status-verdict{font-size:10px;font-weight:600;letter-spacing:0.08em;text-transform:uppercase}
.summary{display:flex;margin-top:22px;border-top:1px solid #16201c;border-bottom:1px solid #dedfd8;break-inside:avoid}
.sum-item{flex:1;min-width:0;padding:12px 16px 13px;border-left:1px solid #e6e7e0}
.sum-item:first-child{padding-left:0;border-left:0}
.sum-item:last-child{padding-right:0}
.sum-label{display:flex;align-items:center;gap:5px;margin-bottom:6px;font-size:9px;font-weight:500;letter-spacing:0.07em;text-transform:uppercase;color:#6b776f}
.sum-dot{width:5px;height:5px;border-radius:50%;flex-shrink:0}
.sum-value{font-size:25px;font-weight:600;letter-spacing:-0.03em;line-height:1.05;color:#16201c}
.sum-value.small{font-size:14px;font-weight:600;letter-spacing:-0.01em;line-height:1.35;white-space:nowrap}
.sum-sub{margin-top:4px;font-size:9px;color:#7a857e;white-space:nowrap}
.columns{display:flex;gap:32px;margin-top:24px}
.panel{flex:1;min-width:0;break-inside:avoid}
.section-label{display:flex;align-items:baseline;gap:7px;padding-bottom:6px;border-bottom:1px solid #16201c;font-size:9.5px;font-weight:600;letter-spacing:0.12em;text-transform:uppercase;color:#16201c}
.section-label .idx{font-family:"IBM Plex Mono",ui-monospace,Consolas,monospace;font-weight:500;letter-spacing:0.02em;color:#9b2d26}
.section-label .note{margin-left:auto;font-size:9.5px;font-weight:400;letter-spacing:0.01em;text-transform:none;color:#7a857e}
.fact{display:flex;align-items:baseline;justify-content:space-between;gap:16px;padding:8px 0;border-bottom:1px solid #e8e8e1}
.fact:last-child{border-bottom:0}
.fact-label{flex-shrink:0;font-size:10.5px;color:#6b776f}
.fact-body{min-width:0;text-align:right}
.fact-value{font-size:11px;font-weight:500;color:#16201c;overflow-wrap:anywhere}
.fact-value.muted{color:#949e96;font-weight:400}
.fact-sub{margin-top:2px;font-size:9px;color:#7a857e}
.dot-status{display:inline-flex;align-items:center;gap:6px;font-size:10.5px;font-weight:600}
.dot-status .sdot{width:6px;height:6px;border-radius:50%;background:currentColor;flex-shrink:0}
.history{margin-top:26px;break-inside:auto}
.history .section-label{break-after:avoid}
table{width:100%;border-collapse:collapse;font-size:10.5px}
thead{display:table-header-group}
tr{break-inside:avoid}
th{padding:8px 8px 7px;border-bottom:1px solid #16201c;text-align:left;font-size:9px;font-weight:600;letter-spacing:0.08em;text-transform:uppercase;color:#6b776f;white-space:nowrap}
th.num,td.num{text-align:right}
th:first-child,td:first-child{padding-left:0}
th:last-child,td:last-child{padding-right:0}
td{padding:8px 8px;border-bottom:1px solid #e8e8e1;color:#54615b;vertical-align:middle}
tbody tr:nth-child(even) td{background:#fafaf6}
tbody tr:last-child td{border-bottom:1px solid #dedfd8}
td.id,td.date,td.num{font-family:"IBM Plex Mono",ui-monospace,Consolas,monospace;font-size:10px;white-space:nowrap}
td.id{color:#7a857e}
td.date{color:#54615b}
td.num{color:#16201c}
td.err-zero{color:#a3ada6}
td.err-bad{color:#a02c25;font-weight:600}
td.empty{padding:24px 0;text-align:center;color:#7a857e;background:none!important}
.status{display:inline-flex;align-items:center;gap:6px;font-size:9.5px;font-weight:600;letter-spacing:0.04em;white-space:nowrap}
.status .sdot{width:6px;height:6px;border-radius:50%;background:currentColor;flex-shrink:0}
.st-success{color:#22684a}
.st-partial{color:#8a5a12}
.st-failed{color:#a02c25}
.st-info{color:#1f5570}
.st-neutral{color:#7a857e}
.foot{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-top:20px;padding-top:8px;border-top:1px solid #dedfd8;font-size:9px;color:#7a857e}
"""

_FONT_DIR = Path(__file__).parent / "assets" / "fonts"
_REPORT_FONTS = (
    ("Archivo", "400 700", "archivo-400-700-latin.woff2"),
    ("IBM Plex Mono", "400", "ibm-plex-mono-400-latin.woff2"),
    ("IBM Plex Mono", "500", "ibm-plex-mono-500-latin.woff2"),
)


@lru_cache(maxsize=1)
def _report_font_css() -> str:
    """Embed the app fonts so the report looks the same offline and in the PDF."""
    parts = []
    for family, weight, filename in _REPORT_FONTS:
        try:
            data = base64.b64encode((_FONT_DIR / filename).read_bytes()).decode("ascii")
        except OSError:
            continue
        parts.append(
            f'@font-face{{font-family:"{family}";font-style:normal;font-weight:{weight};'
            f'src:url(data:font/woff2;base64,{data}) format("woff2")}}'
        )
    return "".join(parts)


AlertLevel = Literal["info", "warn", "error", "critical"]

_LEVEL_COLOURS = {
    "info":     "#60a5fa",
    "warn":     "#fbbf24",
    "error":    "#f87171",
    "critical": "#ff4757",
}
_LEVEL_ICONS = {
    "info":     "ℹ",
    "warn":     "⚠",
    "error":    "✖",
    "critical": "🚨",
}


# ── Alert ─────────────────────────────────────────────────────────────────────

_alert_id_lock    = threading.Lock()
_alert_id_counter = 0


def _next_alert_id() -> int:
    global _alert_id_counter
    with _alert_id_lock:
        _alert_id_counter += 1
        return _alert_id_counter


class Alert:
    def __init__(
        self,
        level: AlertLevel,
        title: str,
        body: str,
        run_id: Optional[int] = None,
    ):
        self.id        = _next_alert_id()
        self.level     = level
        self.title     = title
        self.body      = body
        self.run_id    = run_id
        self.ts        = datetime.now(timezone.utc).isoformat()
        self.dismissed = False

    def to_dict(self) -> dict:
        return {
            "id":        self.id,
            "level":     self.level,
            "title":     self.title,
            "body":      self.body,
            "run_id":    self.run_id,
            "ts":        self.ts,
            "dismissed": self.dismissed,
        }


# ── AlertManager ──────────────────────────────────────────────────────────────

class AlertManager:
    MAX_ALERTS = 200

    def __init__(self, manifest=None):
        self._alerts: deque[Alert] = deque(maxlen=self.MAX_ALERTS)
        self._manifest = manifest

    def add(
        self,
        level: AlertLevel,
        title: str,
        body: str,
        run_id: Optional[int] = None,
    ) -> Alert:
        alert = Alert(level, title, body, run_id)
        if self._manifest is not None:
            alert.id = self._manifest.add_alert(level, title, body, run_id)
            return alert
        self._alerts.appendleft(alert)
        logger.info(f"[alert:{level}] {title}")
        return alert

    def get_all(self, include_dismissed: bool = False) -> list[dict]:
        if self._manifest is not None:
            return list(self._manifest.get_alerts(
                include_dismissed=include_dismissed, limit=self.MAX_ALERTS
            ))
        alerts = list(self._alerts)
        if not include_dismissed:
            alerts = [a for a in alerts if not a.dismissed]
        return [a.to_dict() for a in alerts]

    def dismiss(self, alert_id: int) -> bool:
        if self._manifest is not None:
            return bool(self._manifest.dismiss_alert(alert_id))
        for a in self._alerts:
            if a.id == alert_id:
                a.dismissed = True
                return True
        return False

    def dismiss_all(self) -> int:
        if self._manifest is not None:
            return int(self._manifest.dismiss_all_alerts())
        count = sum(1 for a in self._alerts if not a.dismissed)
        for a in self._alerts:
            a.dismissed = True
        return count

    def unread_count(self) -> int:
        if self._manifest is not None:
            return int(self._manifest.unread_alert_count())
        return sum(1 for a in self._alerts if not a.dismissed)


def _error_summary(errors: list, limit: int = 3) -> str:
    """Build a short error list for alerts, excluding recovered retry entries."""
    unresolved = [
        e for e in errors
        if isinstance(e, dict) and not e.get("retry_succeeded")
    ]
    if not unresolved:
        return ""
    parts = []
    for e in unresolved[:limit]:
        name = e.get("file") or e.get("library") or "file"
        reason = e.get("retry_error") or e.get("error") or "failed"
        parts.append(f"{name}: {reason}")
    summary = "; ".join(parts)
    if len(unresolved) > limit:
        summary += f"; and {len(unresolved) - limit} more"
    return summary


# ── Reporter ──────────────────────────────────────────────────────────────────

class Reporter:
    def __init__(self, config: ConfigManager, manifest=None):
        self._config = config
        self.alerts  = AlertManager(manifest=manifest)
        self._notify_cb: Optional[Callable[[str, str], Coroutine]] = None
        REPORT_DIR.mkdir(parents=True, exist_ok=True)

    def set_notify_callback(
        self, fn: Callable[[str, str], Coroutine]
    ) -> None:
        """Register an async callback(title, body) to forward desktop notifications."""
        self._notify_cb = fn

    # ── Master alert ──────────────────────────────────────────────────────────

    async def alert_and_notify(
        self,
        level: AlertLevel,
        title: str,
        body: str,
        run_id: Optional[int] = None,
        send_email: bool = True,
    ) -> Alert:
        """Log alert, optionally send email, and forward a desktop toast."""
        alert = self.alerts.add(level, title, body, run_id=run_id)
        tasks = []
        if send_email and self._config.smtp_recipients:
            tasks.append(self._send_alert_email(title, body, level, run_id))
        if self._notify_cb:
            tasks.append(self._notify_cb(title, body))
        if tasks:
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for r in results:
                if isinstance(r, Exception):
                    logger.error(f"alert_and_notify task failed: {r}")
        return alert

    # ── Run report ────────────────────────────────────────────────────────────

    async def send_run_report(self, run_state: dict) -> None:
        status = run_state.get("status", "unknown")
        run_id = run_state.get("run_id")
        errors = run_state.get("errors", []) or []

        if status == "failed":
            unresolved = [
                e for e in errors
                if not (isinstance(e, dict) and e.get("retry_succeeded"))
            ]
            count = len(unresolved) or len(errors)
            body = f"{count} error(s)."
            detail = _error_summary(errors)
            if detail:
                body += f" {detail}."
            body += " Check Logs for details."
            await self.alert_and_notify(
                level="error",
                title=f"Backup failed — Run #{run_id}",
                body=body,
                run_id=run_id, send_email=False,
            )
        elif status == "partial":
            failed = run_state.get("files_failed", 0)
            body = f"{failed} file(s) failed to transfer."
            detail = _error_summary(errors)
            if detail:
                body += f" {detail}."
            await self.alert_and_notify(
                level="warn",
                title=f"Backup partial — Run #{run_id}",
                body=body,
                run_id=run_id, send_email=False,
            )
        elif status == "cancelled":
            self.alerts.add(
                "info",
                f"Backup cancelled — Run #{run_id}",
                f"{run_state.get('files_transferred', 0)} files transferred before stopping.",
                run_id=run_id,
            )
        else:
            self.alerts.add(
                "info",
                f"Backup complete — Run #{run_id}",
                f"{run_state.get('files_transferred', 0)} files transferred.",
                run_id=run_id,
            )
            if self._notify_cb:
                await self._notify_cb(
                    f"GhostBackup — Run #{run_id} complete",
                    f"{run_state.get('files_transferred', 0)} files transferred successfully.",
                )

        if not self._config.smtp_recipients:
            return

        subject    = f"[GhostBackup] Run #{run_id} — {status.upper()}"
        body_html  = self._build_run_email_html(run_state)
        body_plain = self._build_run_email_plain(run_state)
        try:
            await asyncio.to_thread(self._send_email, subject, body_html, body_plain)
            logger.info(f"Run report email sent for run #{run_id}")
        except Exception as e:
            logger.error(f"Failed to send run report email: {e}")

    # ── Alert email ───────────────────────────────────────────────────────────

    async def _send_alert_email(
        self,
        title: str,
        body: str,
        level: AlertLevel,
        run_id: Optional[int],
    ) -> None:
        colour = _LEVEL_COLOURS.get(level, "#8b8fa8")
        icon   = _LEVEL_ICONS.get(level, "•")
        tag    = f" · Run #{run_id}" if run_id else ""
        subject = f"[GhostBackup {level.upper()}] {title}{tag}"
        html_title = _html.escape(str(title))
        html_body = _html.escape(str(body))
        ts      = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        html = f"""<!DOCTYPE html><html><body style="font-family:'Segoe UI',Arial,sans-serif;background:#0e0f11;color:#e8eaf0;padding:0;margin:0">
<div style="max-width:560px;margin:32px auto;background:#13141a;border:1px solid #1e2030;border-radius:12px;overflow:hidden">
  <div style="background:#1a1d26;padding:20px 24px;border-bottom:1px solid #1e2030">
    <div style="font-size:16px;font-weight:700;color:#f0f1f5">GhostBackup</div>
  </div>
  <div style="padding:20px 24px;border-left:4px solid {colour}">
    <div style="font-size:11px;font-weight:600;color:{colour};text-transform:uppercase;letter-spacing:1px;margin-bottom:6px">{icon} {level.upper()} ALERT{tag}</div>
    <div style="font-size:18px;font-weight:700;color:#f0f1f5;margin-bottom:8px">{html_title}</div>
    <div style="font-size:14px;color:#8b8fa8;line-height:1.6">{html_body}</div>
  </div>
  <div style="padding:14px 24px;border-top:1px solid #1e2030">
    <div style="font-size:11px;color:#555872;font-family:monospace">{ts}</div>
  </div>
</div></body></html>"""
        plain = f"[GhostBackup {level.upper()}] {title}\n{body}\n\nTime: {ts}"
        try:
            await asyncio.to_thread(self._send_email, subject, html, plain)
        except Exception as e:
            logger.error(f"Alert email failed: {e}")

    # ── Restore drill report ──────────────────────────────────────────────────

    async def send_drill_report(self, result: dict, cfg=None) -> None:
        status = str(result.get("status") or "unknown")
        ok = status == "success"
        title = (
            f"Restore drill passed — {result.get('files_checked', 0)} files verified"
            if ok else
            f"Restore drill failed — {result.get('files_failed', 0)} of "
            f"{result.get('files_checked', 0)} files failed"
        )
        body = str(result.get("notes") or title)
        self.alerts.add("info" if ok else "error", title, body)
        if self._notify_cb:
            try:
                await self._notify_cb(title, body)
            except Exception:
                pass
        email_enabled = (
            True if cfg is None
            else bool(getattr(cfg, "restore_drill_email_report", True))
        )
        if not email_enabled or not self._config.smtp_recipients:
            return
        html = _build_drill_email_html(result)
        plain = (
            f"{title}\n{body}\n"
            f"Files checked: {result.get('files_checked', 0)}\n"
            f"Failed: {result.get('files_failed', 0)}\n"
            f"Skipped: {result.get('files_skipped', 0)}\n"
            f"Duration: {result.get('duration_seconds', 0)}s"
        )
        subject = f"[GhostBackup] Restore drill — {status.upper()}"
        try:
            await asyncio.to_thread(self._send_email, subject, html, plain)
        except Exception as e:
            logger.error(f"Restore drill email failed: {e}")

    # ── Specific alert helpers ────────────────────────────────────────────────

    async def send_watchdog_alert(
        self,
        elapsed_minutes: int,
        max_minutes: int,
        run_id: Optional[int] = None,
    ) -> None:
        await self.alert_and_notify(
            level="critical",
            title=f"Backup stalled — running {elapsed_minutes}m (limit {max_minutes}m)",
            body=(
                f"The backup job has been running for {elapsed_minutes} minutes, "
                f"exceeding the {max_minutes}-minute limit. "
                "Check the Logs tab and restart if the job is frozen."
            ),
            run_id=run_id, send_email=True,
        )

    async def send_circuit_breaker_alert(
        self,
        library: str,
        fail_rate_pct: float,
        run_id: Optional[int] = None,
    ) -> None:
        await self.alert_and_notify(
            level="error",
            title=f"Circuit breaker tripped — {library}",
            body=(
                f"Library '{library}' exceeded the failure threshold "
                f"({fail_rate_pct:.0f}% of files failed). "
                "The library was skipped to protect the rest of the backup."
            ),
            run_id=run_id, send_email=True,
        )

    async def send_retry_alert(
        self,
        attempt: int,
        max_attempts: int,
        error: str,
        run_id: Optional[int] = None,
    ) -> None:
        final = attempt == max_attempts
        await self.alert_and_notify(
            level="critical" if final else "warn",
            title=(
                f"All {max_attempts} backup attempts failed"
                if final
                else f"Backup attempt {attempt} failed — retrying"
            ),
            body=(
                f"GhostBackup exhausted all retry attempts. Last error: {error}"
                if final
                else f"Error: {error}. Attempt {attempt} of {max_attempts}."
            ),
            run_id=run_id, send_email=final,
        )

    # ── Test email ────────────────────────────────────────────────────────────

    async def send_test_email(self) -> None:
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
        html = f"""<!DOCTYPE html><html><body style="font-family:'Segoe UI',Arial,sans-serif;background:#0e0f11;color:#e8eaf0;padding:0;margin:0">
<div style="max-width:560px;margin:32px auto;background:#13141a;border:1px solid #1e2030;border-radius:12px;overflow:hidden">
  <div style="background:#1a1d26;padding:20px 24px;border-bottom:1px solid #1e2030">
    <div style="font-size:16px;font-weight:700;color:#f0f1f5">GhostBackup</div>
  </div>
  <div style="padding:24px;border-left:4px solid #34d399">
    <div style="font-size:18px;font-weight:700;color:#34d399;margin-bottom:8px">✓ SMTP Verified</div>
    <div style="font-size:14px;color:#8b8fa8;line-height:1.6">Email configuration is working. GhostBackup will send run summaries and failure alerts to this address.</div>
  </div>
  <div style="padding:14px 24px;border-top:1px solid #1e2030">
    <div style="font-size:11px;color:#555872;font-family:monospace">{ts}</div>
  </div>
</div></body></html>"""
        await asyncio.to_thread(
            self._send_email,
            "[GhostBackup] SMTP Test — Configuration Verified",
            html,
            "GhostBackup SMTP test successful.",
        )

    # ── Rich run report HTML ──────────────────────────────────────────────────

    def _build_run_email_html(self, run: dict) -> str:
        status     = run.get("status", "unknown")
        run_id     = _html.escape(str(run.get("run_id", "?")))
        started    = _html.escape(run.get("started_at", "")[:19].replace("T", " "))
        finished   = _html.escape(run.get("finished_at", "")[:19].replace("T", " "))
        files_ok   = run.get("files_transferred", 0)
        files_fail = run.get("files_failed", 0)
        bytes_tx   = _fmt_bytes(run.get("bytes_transferred", 0))
        errors     = run.get("errors", [])

        status_colour = {
            "success": "#34d399", "partial": "#fbbf24", "failed": "#f87171",
            "interrupted": "#f87171", "cancelled": "#fbbf24",
        }.get(status, "#8b8fa8")
        status_icon = {
            "success": "✓", "partial": "⚠", "failed": "✖",
            "interrupted": "✖", "cancelled": "■",
        }.get(status, "•")

        _status_colours = {"success": "#34d399", "partial": "#fbbf24", "failed": "#f87171"}
        lib_rows = "".join(
            '<tr>'
            f'<td style="padding:10px 14px;border-bottom:1px solid #1e2030;color:#f0f1f5;font-weight:500">{_html.escape(str(lib_name))}</td>'
            f'<td style="padding:10px 14px;border-bottom:1px solid #1e2030;color:{_status_colours.get(lib_data.get("status",""), "#8b8fa8")};font-weight:600;font-size:11px;text-transform:uppercase">{_html.escape(str(lib_data.get("status", "unknown")))}</td>'
            f'<td style="padding:10px 14px;border-bottom:1px solid #1e2030;color:#8b8fa8;font-family:monospace">{lib_data.get("files_transferred", 0)}</td>'
            f'<td style="padding:10px 14px;border-bottom:1px solid #1e2030;color:{"#f87171" if lib_data.get("files_failed") else "#555872"};font-family:monospace">{lib_data.get("files_failed", 0)}</td>'
            '</tr>'
            for lib_name, lib_data in run.get("libraries", {}).items()
        ) or '<tr><td colspan="4" style="padding:12px 14px;color:#555872;text-align:center">No library data</td></tr>'

        err_parts = []
        for e in errors[:10]:
            detail = e.get("retry_error") or e.get("error", "?")
            suffix = " (retry succeeded)" if e.get("retry_succeeded") else ""
            err_parts.append(
                f'<li style="color:#f87171;margin-bottom:5px;font-size:12px;font-family:monospace">'
                f'<span style="color:#8b8fa8">{_html.escape(str(e.get("file", "?")))}</span> — {_html.escape(str(detail))}{_html.escape(suffix)}'
                f'</li>'
            )
        err_items = "".join(err_parts)
        overflow = (
            f'<li style="color:#555872;font-size:11px">…and {len(errors)-10} more</li>'
            if len(errors) > 10 else ""
        )
        err_html = (
            f'<div style="padding:0 24px">'
            f'<div style="background:#1a1010;border:1px solid rgba(248,113,113,0.2);'
            f'border-left:4px solid #f87171;border-radius:8px;padding:16px;margin-top:0">'
            f'<div style="color:#f87171;font-weight:700;font-size:12px;text-transform:uppercase;'
            f'letter-spacing:0.5px;margin-bottom:10px">✖ Errors ({len(errors)})</div>'
            f'<ul style="margin:0;padding-left:16px">{err_items}{overflow}</ul></div></div>'
        ) if errors else ""

        stats = "".join(
            f'<div style="flex:1;padding:16px 20px;border-right:1px solid #1e2030">'
            f'<div style="font-size:10px;color:#555872;text-transform:uppercase;'
            f'letter-spacing:0.8px;margin-bottom:5px">{label}</div>'
            f'<div style="font-size:22px;font-weight:800;color:{colour};letter-spacing:-0.5px">{val}</div>'
            f'</div>'
            for label, val, colour in [
                ("Files OK", str(files_ok),   "#34d399"),
                ("Failed",   str(files_fail), "#f87171" if files_fail else "#555872"),
                ("Data",     bytes_tx,        "#8b8fa8"),
            ]
        )

        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        return (
            f'<!DOCTYPE html><html><body style="font-family:\'Segoe UI\',Arial,sans-serif;'
            f'background:#0e0f11;color:#e8eaf0;padding:0;margin:0">'
            f'<div style="max-width:600px;margin:32px auto;background:#13141a;'
            f'border:1px solid #1e2030;border-radius:12px;overflow:hidden">'
            f'<div style="background:#1a1d26;padding:20px 24px;border-bottom:1px solid #1e2030">'
            f'<div style="font-size:17px;font-weight:800;color:#f0f1f5">GhostBackup</div></div>'
            f'<div style="padding:24px;border-bottom:1px solid #1e2030;border-left:4px solid {status_colour}">'
            f'<div style="font-size:20px;font-weight:800;color:#f0f1f5">'
            f'{status_icon} Run #{run_id} — {status.upper()}</div>'
            f'<div style="font-size:12px;color:#555872;font-family:monospace">'
            f'{started} → {finished} UTC</div></div>'
            f'<div style="display:flex;background:#1a1d26;border-bottom:1px solid #1e2030">{stats}</div>'
            f'<div style="padding:20px 24px 16px">'
            f'<div style="font-size:11px;font-weight:600;color:#555872;text-transform:uppercase;'
            f'letter-spacing:0.8px;margin-bottom:12px">Library Breakdown</div>'
            f'<table style="width:100%;border-collapse:collapse;background:#1a1d26;'
            f'border:1px solid #1e2030;border-radius:8px;overflow:hidden">'
            f'<thead><tr style="background:#21253a">'
            f'<th style="padding:8px 14px;text-align:left;font-size:10px;color:#555872;'
            f'text-transform:uppercase;letter-spacing:0.5px">Library</th>'
            f'<th style="padding:8px 14px;text-align:left;font-size:10px;color:#555872;'
            f'text-transform:uppercase;letter-spacing:0.5px">Status</th>'
            f'<th style="padding:8px 14px;text-align:left;font-size:10px;color:#555872;'
            f'text-transform:uppercase;letter-spacing:0.5px">Transferred</th>'
            f'<th style="padding:8px 14px;text-align:left;font-size:10px;color:#555872;'
            f'text-transform:uppercase;letter-spacing:0.5px">Failed</th>'
            f'</tr></thead><tbody>{lib_rows}</tbody></table></div>'
            f'{err_html}'
            f'<div style="padding:16px 24px;border-top:1px solid #1e2030">'
            f'<div style="font-size:11px;color:#555872;font-family:monospace">{ts}</div>'
            f'</div></div></body></html>'
        )

    def _build_run_email_plain(self, run: dict) -> str:
        status   = run.get("status", "unknown").upper()
        run_id   = run.get("run_id", "?")
        files_ok = run.get("files_transferred", 0)
        bytes_tx = _fmt_bytes(run.get("bytes_transferred", 0))
        errors   = run.get("errors", [])
        lines = [
            f"GhostBackup Run #{run_id} — {status}",
            "=" * 40,
            f"Files transferred : {files_ok}",
            f"Data transferred  : {bytes_tx}",
            f"Errors            : {len(errors)}",
            "",
        ]
        if errors:
            lines.append("Errors:")
            for e in errors[:10]:
                detail = e.get("retry_error") or e.get("error", "?")
                suffix = " (retry succeeded)" if e.get("retry_succeeded") else ""
                lines.append(f"  - {e.get('file','?')}: {detail}{suffix}")
        return "\n".join(lines)

    # ── SMTP ──────────────────────────────────────────────────────────────────

    def _send_email(self, subject: str, body_html: str, body_plain: str) -> None:
        host, port     = self._config.smtp_host, self._config.smtp_port
        user, password = self._config.smtp_user, self._config.smtp_password
        recipients     = self._config.smtp_recipients
        if not recipients or not user:
            return
        msg            = MIMEMultipart("alternative")
        msg["Subject"] = subject
        msg["From"]    = f"GhostBackup <{user}>"
        msg["To"]      = ", ".join(recipients)
        msg.attach(MIMEText(body_plain, "plain"))
        msg.attach(MIMEText(body_html,  "html"))
        context = ssl.create_default_context()
        with smtplib.SMTP(host, port, timeout=15) as server:
            if self._config.smtp_use_tls:
                server.starttls(context=context)
            if password:
                server.login(user, password)
            server.sendmail(user, recipients, msg.as_string())


# ── Health report ──────────────────────────────────────────────────────────────

def _fmt_report_time(iso: Optional[str]) -> str:
    if not iso:
        return "—"
    return iso[:16].replace("T", " ")


_STATUS_TONES = {
    "success":   "st-success",
    "partial":   "st-partial",
    "failed":    "st-failed",
    "interrupted": "st-failed",
    "running":   "st-info",
    "cancelled": "st-neutral",
}


def _status_chip(status: str) -> str:
    tone = _STATUS_TONES.get(status, "st-neutral")
    return (
        f'<span class="status {tone}"><span class="sdot"></span>'
        f'{_html.escape(status.upper())}</span>'
    )


def _build_drill_email_html(result: dict) -> str:
    esc = _html.escape
    status = str(result.get("status") or "unknown")
    ok = status == "success"
    colour = "#34d399" if ok else "#f87171"
    ts = esc(str(result.get("checked_at") or "")[:19].replace("T", " "))
    errors = result.get("errors") or []
    err_rows = "".join(
        '<li style="color:#f87171;margin-bottom:5px;font-size:12px;font-family:monospace">'
        f'{esc(str(e.get("file") or "file"))} — {esc(str(e.get("error") or "failed"))}</li>'
        for e in errors[:10] if isinstance(e, dict)
    )
    err_html = (
        f'<ul style="margin:10px 0 0;padding-left:16px">{err_rows}</ul>'
        if err_rows else ""
    )
    return (
        '<!DOCTYPE html><html><body style="font-family:\'Segoe UI\',Arial,sans-serif;'
        'background:#0e0f11;color:#e8eaf0;padding:0;margin:0">'
        '<div style="max-width:560px;margin:32px auto;background:#13141a;'
        'border:1px solid #1e2030;border-radius:12px;overflow:hidden">'
        '<div style="background:#1a1d26;padding:20px 24px;border-bottom:1px solid #1e2030">'
        '<div style="font-size:16px;font-weight:700;color:#f0f1f5">GhostBackup</div></div>'
        f'<div style="padding:20px 24px;border-left:4px solid {colour}">'
        f'<div style="font-size:11px;font-weight:600;color:{colour};text-transform:uppercase;'
        f'letter-spacing:1px;margin-bottom:6px">Restore drill · {esc(status.upper())}</div>'
        f'<div style="font-size:18px;font-weight:700;color:#f0f1f5;margin-bottom:8px">'
        f'{esc(str(result.get("notes") or "Restore drill"))}</div>'
        f'<div style="font-size:14px;color:#8b8fa8;line-height:1.6">'
        f'Files checked: {esc(str(result.get("files_checked", 0)))} · '
        f'Failed: {esc(str(result.get("files_failed", 0)))} · '
        f'Skipped: {esc(str(result.get("files_skipped", 0)))} · '
        f'Duration: {esc(str(result.get("duration_seconds", 0)))}s</div>'
        f'{err_html}'
        '</div><div style="padding:14px 24px;border-top:1px solid #1e2030">'
        f'<div style="font-size:11px;color:#555872;font-family:monospace">{ts}</div>'
        '</div></div></body></html>'
    )


def build_health_report_html(runs: list[dict], meta: dict) -> str:
    """Build the self-contained health report page that the app prints to PDF."""
    esc = _html.escape
    ok      = sum(1 for r in runs if r.get("status") == "success")
    partial = sum(1 for r in runs if r.get("status") == "partial")
    failed  = sum(1 for r in runs if r.get("status") == "failed")
    last_ok = next((r for r in runs if r.get("status") == "success"), None)

    rows = "".join(
        "<tr>"
        f'<td class="id">#{esc(str(r.get("id", "")))}</td>'
        f'<td class="date">{esc(str(r.get("started_at", ""))[:10])}</td>'
        f'<td>{_status_chip(str(r.get("status", "unknown")))}</td>'
        f'<td class="num">{esc(str(r.get("files_transferred", 0)))}</td>'
        f'<td class="num">{esc(str(r.get("bytes_human", "—")))}</td>'
        f'<td class="num">{esc(str(r.get("duration_human", "—")))}</td>'
        f'<td class="num {"err-bad" if r.get("files_failed") else "err-zero"}">'
        f'{esc(str(r.get("files_failed", 0)))}</td>'
        "</tr>"
        for r in runs
    ) or '<tr><td colspan="7" class="empty">No runs recorded yet</td></tr>'

    verify = meta.get("last_verify")
    verify_bad = False
    if isinstance(verify, dict):
        verify_bad = bool(verify.get("failed") or verify.get("missing"))
        verify_html = (
            f'<div class="fact-body"><div class="fact-value" '
            f'style="color:{"#a02c25" if verify_bad else "#22684a"};font-weight:600">'
            f"{esc(str(verify.get('verified', 0)))} OK · "
            f"{esc(str(verify.get('failed', 0)))} corrupt · "
            f"{esc(str(verify.get('missing', 0)))} missing</div>"
            f'<div class="fact-sub mono">{esc(_fmt_report_time(verify.get("ran_at")))} UTC</div></div>'
        )
    else:
        verify_html = '<div class="fact-body"><div class="fact-value muted">Not run yet</div></div>'

    drill = meta.get("last_drill")
    if drill:
        drill_html = (
            f'<div class="fact-body"><div class="fact-value mono">'
            f'{esc(_fmt_report_time(drill))}</div></div>'
        )
    else:
        drill_html = '<div class="fact-body"><div class="fact-value muted">No drill recorded</div></div>'

    encryption = str(meta.get("encryption", ""))
    enc_on = encryption.lower() == "enabled"
    encrypt_html = (
        '<div class="fact-body"><span class="dot-status" '
        f'style="color:{"#22684a" if enc_on else "#7a857e"}">'
        f'<span class="sdot"></span>{esc(encryption or "Unknown")}</span></div>'
    )

    latest = runs[0] if runs else None
    latest_status = str(latest.get("status", "")) if latest else ""
    latest_id = str(latest.get("id", "")) if latest else ""
    if not runs:
        verdict, verdict_colour = "NO HISTORY", "#7a857e"
        summary_line = "No backup runs recorded yet."
    elif verify_bad and latest_status == "success":
        verdict, verdict_colour = "ATTENTION", "#a02c25"
        summary_line = (
            "Latest backup succeeded, but the last verification found "
            "corrupt or missing files."
        )
    elif verify_bad:
        verdict, verdict_colour = "ATTENTION", "#a02c25"
        summary_line = (
            f"Latest run #{esc(latest_id)} is {esc(latest_status or 'unknown')}. "
            "The last verification found corrupt or missing files."
        )
    elif latest_status == "success":
        verdict, verdict_colour = "HEALTHY", "#22684a"
        summary_line = f"Latest run #{esc(latest_id)} succeeded."
        if isinstance(verify, dict):
            summary_line += (
                " Last verification passed on "
                f"{esc(_fmt_report_time(verify.get('ran_at')))} UTC."
            )
    elif latest_status == "partial":
        verdict, verdict_colour = "PARTIAL", "#8a5a12"
        summary_line = f"Latest run #{esc(latest_id)} finished with some failed files."
    elif latest_status == "cancelled":
        verdict, verdict_colour = "ATTENTION", "#a02c25"
        summary_line = f"Latest run #{esc(latest_id)} was cancelled."
    elif latest_status == "interrupted":
        verdict, verdict_colour = "ATTENTION", "#a02c25"
        summary_line = f"Latest run #{esc(latest_id)} was interrupted."
    elif latest_status == "running":
        verdict, verdict_colour = "RUNNING", "#1f5570"
        summary_line = f"Run #{esc(latest_id)} is still running."
    else:
        verdict, verdict_colour = "ATTENTION", "#a02c25"
        summary_line = (
            f"Latest run #{esc(latest_id)} did not complete "
            f"({esc(latest_status or 'unknown')})."
        )

    success_rate = f"{round(ok / len(runs) * 100)}% success rate" if runs else "No runs yet"
    last_ok_text = f"Run #{esc(str(last_ok.get('id', '')))}" if last_ok else "Never"
    last_ok_sub = (
        f"{esc(_fmt_report_time(last_ok.get('started_at')))} UTC"
        if last_ok else "No successful run yet"
    )
    generated = esc(str(meta.get("generated", "")))
    version   = esc(str(meta.get("version", "")))
    version_note = f" · v{version}" if version else ""
    history_note = f"Last {len(runs)} runs" if runs else "No runs"

    def fact(label: str, body_html: str) -> str:
        return (
            f'<div class="fact"><div class="fact-label">{esc(label)}</div>'
            f'{body_html}</div>'
        )

    logo = (
        '<svg class="mark" width="24" height="24" viewBox="0 0 32 32" aria-hidden="true">'
        '<path fill="currentColor" fill-rule="evenodd" '
        'd="M6 24.5V14a10 10 0 0 1 20 0v10.5Q23.5 20.4 21 24.5Q18.5 20.4 16 24.5'
        'Q13.5 20.4 11 24.5Q8.5 20.4 6 24.5Z M12.4 11.7a1.6 1.6 0 1 0 0 3.2 '
        '1.6 1.6 0 1 0 0-3.2Z M19.6 11.7a1.6 1.6 0 1 0 0 3.2 1.6 1.6 0 1 0 0-3.2Z"/></svg>'
    )

    body = (
        '<header class="top">'
        f'<div class="brand">{logo}<span class="brand-name">GhostBackup</span></div>'
        f'<div class="top-meta mono">Generated {generated}<br>'
        f'Version <span class="ver">{version or "—"}</span></div>'
        '</header>'
        '<div class="head">'
        '<div class="eyebrow">Backup status</div>'
        '<h1>Health Report</h1>'
        '<div class="status-line">'
        f'<span class="status-dot" style="background:{verdict_colour}"></span>'
        f'<span class="status-verdict" style="color:{verdict_colour}">{verdict}</span>'
        f'<span>{summary_line}</span>'
        '</div>'
        '</div>'
        '<section class="summary">'
        '<div class="sum-item"><div class="sum-label">Total runs</div>'
        f'<div class="sum-value">{len(runs)}</div>'
        '<div class="sum-sub">In this report</div></div>'
        '<div class="sum-item"><div class="sum-label">'
        '<span class="sum-dot" style="background:#22684a"></span>Success</div>'
        f'<div class="sum-value">{ok}</div>'
        f'<div class="sum-sub">{esc(success_rate)}</div></div>'
        '<div class="sum-item"><div class="sum-label">'
        '<span class="sum-dot" style="background:#8a5a12"></span>Partial</div>'
        f'<div class="sum-value">{partial}</div>'
        '<div class="sum-sub">Files failed or skipped</div></div>'
        '<div class="sum-item"><div class="sum-label">'
        '<span class="sum-dot" style="background:#a02c25"></span>Failed</div>'
        f'<div class="sum-value">{failed}</div>'
        '<div class="sum-sub">Run did not complete</div></div>'
        '<div class="sum-item"><div class="sum-label">Last good backup</div>'
        f'<div class="sum-value small">{last_ok_text}</div>'
        f'<div class="sum-sub mono">{last_ok_sub}</div></div>'
        '</section>'
        '<div class="columns">'
        '<section class="panel">'
        '<div class="section-label"><span class="idx">01</span>Backup configuration</div>'
        + fact("Schedule", f'<div class="fact-body"><div class="fact-value">{esc(str(meta.get("schedule", "")))}</div></div>')
        + fact("Primary SSD", f'<div class="fact-body"><div class="fact-value mono">{esc(str(meta.get("ssd_path", "")))}</div></div>')
        + fact("Mirror SSD", f'<div class="fact-body"><div class="fact-value mono">{esc(str(meta.get("secondary_ssd_path", "")))}</div></div>')
        + '</section>'
        '<section class="panel">'
        '<div class="section-label"><span class="idx">02</span>Protection status</div>'
        + fact("Encryption", encrypt_html)
        + fact("Retention", f'<div class="fact-body"><div class="fact-value">{esc(str(meta.get("retention", "")))}</div></div>')
        + fact("Last verification", verify_html)
        + fact("Last restore drill", drill_html)
        + '</section>'
        '</div>'
        '<section class="history">'
        '<div class="section-label"><span class="idx">03</span>Run history'
        f'<span class="note">{history_note}</span></div>'
        '<table><thead><tr>'
        '<th>#</th><th>Date</th><th>Status</th><th class="num">Files</th>'
        '<th class="num">Data</th><th class="num">Duration</th><th class="num">Errors</th>'
        f'</tr></thead><tbody>{rows}</tbody></table>'
        '</section>'
        '<div class="foot">'
        '<span>GhostBackup · Health Report</span>'
        f'<span class="mono">{generated}{version_note}</span>'
        '</div>'
    )
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        '<title>GhostBackup Health Report</title>'
        f'<style>{_report_font_css()}{_HEALTH_REPORT_CSS}</style></head>'
        f'<body>{body}</body></html>'
    )


def build_drill_report_html(history: list[dict], meta: dict) -> str:
    """Build the self-contained restore drill report page printed to PDF."""
    esc = _html.escape
    rows_in = [r for r in (history or []) if isinstance(r, dict)]
    last = rows_in[0] if rows_in else None
    last_ok = meta.get("last_completed")
    if last_ok:
        verdict = "PASSED"
        verdict_colour = "#22684a"
        summary_line = (
            f"Last successful restore drill: {esc(_fmt_report_time(str(last_ok)))} UTC."
        )
        if last and last.get("status") == "failed":
            verdict = "ATTENTION"
            verdict_colour = "#a02c25"
            summary_line = (
                f"Latest drill failed on "
                f"{esc(_fmt_report_time(str(last.get('due_date') or '')))} UTC. "
                f"Last successful drill: {esc(_fmt_report_time(str(last_ok)))} UTC."
            )
    elif last is not None:
        verdict = "FAILED"
        verdict_colour = "#a02c25"
        summary_line = "No restore drill has passed yet."
    else:
        verdict = "NO DRILLS"
        verdict_colour = "#7a857e"
        summary_line = "No restore drill has been recorded yet."

    rows = ""
    for r in rows_in:
        status = str(r.get("status") or "unknown")
        details = r.get("details") if isinstance(r.get("details"), dict) else {}
        errs = details.get("errors") if isinstance(details, dict) else []
        reason = ""
        if isinstance(errs, list) and errs:
            first = errs[0] if isinstance(errs[0], dict) else {}
            reason = f"{first.get('file') or ''} {first.get('error') or ''}".strip()
        when = r.get("completed_at") or r.get("due_date") or ""
        rows += (
            "<tr>"
            f'<td class="id">#{esc(str(r.get("id", "")))}</td>'
            f'<td class="date">{esc(_fmt_report_time(str(when)))}</td>'
            f'<td>{esc(str(r.get("kind") or "manual"))}</td>'
            f'<td>{_status_chip(status)}</td>'
            f'<td class="num">{esc(str(r.get("files_checked", 0)))}</td>'
            f'<td class="num {"err-bad" if r.get("files_failed") else "err-zero"}">'
            f'{esc(str(r.get("files_failed", 0)))}</td>'
            f'<td>{esc(reason or str(r.get("notes") or ""))}</td>'
            "</tr>"
        )
    if not rows:
        rows = '<tr><td colspan="7" class="empty">No restore drills recorded yet</td></tr>'

    generated = esc(str(meta.get("generated", "")))
    version = esc(str(meta.get("version", "")))
    version_note = f" · v{version}" if version else ""
    interval = esc(str(meta.get("interval_days", 30)))
    files_count = esc(str(meta.get("files_count", 3)))

    def fact(label: str, value: str) -> str:
        return (
            f'<div class="fact"><div class="fact-label">{esc(label)}</div>'
            f'<div class="fact-body"><div class="fact-value mono">{value}</div></div></div>'
        )

    body = (
        '<header class="top">'
        '<div class="brand"><span class="brand-name">GhostBackup</span></div>'
        f'<div class="top-meta mono">Generated {generated}<br>'
        f'Version <span class="ver">{version or "—"}</span></div>'
        '</header>'
        '<div class="head">'
        '<div class="eyebrow">Restore assurance</div>'
        '<h1>Restore Drill Report</h1>'
        '<div class="status-line">'
        f'<span class="status-dot" style="background:{verdict_colour}"></span>'
        f'<span class="status-verdict" style="color:{verdict_colour}">{verdict}</span>'
        f'<span>{summary_line}</span>'
        '</div></div>'
        '<section class="summary">'
        '<div class="sum-item"><div class="sum-label">Drills shown</div>'
        f'<div class="sum-value">{len(rows_in)}</div>'
        '<div class="sum-sub">Latest history</div></div>'
        '<div class="sum-item"><div class="sum-label">Passed</div>'
        f'<div class="sum-value">{sum(1 for r in rows_in if r.get("status") == "success")}</div>'
        '<div class="sum-sub">Hash checks OK</div></div>'
        '<div class="sum-item"><div class="sum-label">Failed</div>'
        f'<div class="sum-value">{sum(1 for r in rows_in if r.get("status") == "failed")}</div>'
        '<div class="sum-sub">Needs attention</div></div>'
        '<div class="sum-item"><div class="sum-label">Interval</div>'
        f'<div class="sum-value small">Every {interval} days</div>'
        f'<div class="sum-sub">{files_count} files per drill</div></div>'
        '</section>'
        '<div class="columns">'
        '<section class="panel">'
        '<div class="section-label"><span class="idx">01</span>Drill settings</div>'
        + fact("Schedule", esc(str(meta.get("schedule", ""))))
        + fact("Primary SSD", esc(str(meta.get("ssd_path", ""))))
        + fact("Sample size", f"{files_count} files")
        + '</section>'
        '<section class="panel">'
        '<div class="section-label"><span class="idx">02</span>Last passing drill</div>'
        + fact("Completed", esc(_fmt_report_time(str(last_ok))) if last_ok else "None")
        + '</section>'
        '</div>'
        '<section class="history">'
        '<div class="section-label"><span class="idx">03</span>Drill history'
        f'<span class="note">Last {len(rows_in)} drills</span></div>'
        '<table><thead><tr>'
        '<th>#</th><th>Date</th><th>Trigger</th><th>Status</th>'
        '<th class="num">Checked</th><th class="num">Failed</th><th>Detail</th>'
        f'</tr></thead><tbody>{rows}</tbody></table>'
        '</section>'
        '<div class="foot">'
        '<span>GhostBackup · Restore Drill Report</span>'
        f'<span class="mono">{generated}{version_note}</span>'
        '</div>'
    )
    return (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        '<title>GhostBackup Restore Drill Report</title>'
        f'<style>{_report_font_css()}{_HEALTH_REPORT_CSS}</style></head>'
        f'<body>{body}</body></html>'
    )


