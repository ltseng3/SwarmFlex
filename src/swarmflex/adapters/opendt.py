"""Read-only OpenDT observation adapter.

References documented GET /api/power (simulated_power in W). This intentionally
rejects hypothetical per-job scheduling: OpenDT does not provide that control API.
A future scenario runner must implement DatacenterSimulator.evaluate behind this port.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Sequence
from urllib.parse import urlencode
from urllib.request import urlopen

from ..ports import CapabilityUnavailable, DcForecast, LocalJob, ScheduleChange


class OpenDTObservationAdapter:
    def __init__(
        self, base_url: str, epoch_utc: datetime, max_staleness_s: int = 900,
        sample_interval_s: int = 60, timeout_s: float = 5.0,
    ) -> None:
        if not base_url.startswith(("http://", "https://")):
            raise ValueError("OpenDT base_url must use HTTP(S)")
        if epoch_utc.tzinfo is None:
            raise ValueError("epoch_utc must have a timezone")
        if max_staleness_s <= 0 or not 1 <= sample_interval_s <= 3600:
            raise ValueError("invalid staleness or sampling interval")
        self.base_url = base_url.rstrip("/")
        self.epoch_utc = epoch_utc.astimezone(UTC)
        self.max_staleness_s = max_staleness_s
        self.sample_interval_s = sample_interval_s
        self.timeout_s = timeout_s

    def capabilities(self) -> frozenset[str]:
        return frozenset({"observe"})

    def observe(self, site_id: str, at_s: int, jobs: Sequence[LocalJob]) -> DcForecast:
        """Observe ONLY; private jobs are ignored because OpenDT owns its own workload."""
        target = self.epoch_utc + timedelta(seconds=at_s)
        query = urlencode({"interval_seconds": self.sample_interval_s})
        with urlopen(f"{self.base_url}/api/power?{query}", timeout=self.timeout_s) as response:
            payload = json.load(response)
        rows = payload.get("data", [])
        candidate = None
        for row in rows:
            ts = datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00")).astimezone(UTC)
            if ts <= target and (candidate is None or ts > candidate[0]):
                candidate = (ts, float(row["simulated_power"]))
        if candidate is None:
            raise CapabilityUnavailable("OpenDT has no observation at or before the requested time")
        observed_at, watts = candidate
        if (target - observed_at).total_seconds() > self.max_staleness_s:
            raise CapabilityUnavailable("OpenDT observation too stale for a flexibility decision")
        return DcForecast(site_id, at_s, round(watts / 1000), backend="opendt_read_only")

    def evaluate(
        self, site_id: str, at_s: int, jobs: Sequence[LocalJob], change: ScheduleChange
    ) -> DcForecast:
        raise CapabilityUnavailable(
            "OpenDT REST API has no arbitrary per-job scenario evaluation endpoint. "
            "Provide a separate OpenDC scenario runner or another DatacenterSimulator."
        )
