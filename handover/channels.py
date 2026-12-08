"""Channel router: when one model provider says 429, the shift keeps moving.

A "channel" is not a model. It is the concrete path to one: platform + account +
device. The same account on another machine is a different channel, because
rate limits are frequently per-device or per-IP -- a lesson learned the hard
way: swapping accounts did not lift a device-level 429.

Channels are scored on success rate, declared cost, remaining quota and
cooldown. A rate-limit response puts the channel into an explicit cooldown
window instead of retrying it immediately, because "retry now" is how a
worker burns its remaining budget on a wall.
"""
from __future__ import annotations

import json
import math
import time
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Iterable


@dataclass
class Channel:
    id: str
    platform: str = ""
    account: str = ""
    device: str = ""
    weight: float = 1.0
    cost_per_call: float = 0.0
    quota_daily: int = 0
    enabled: bool = True
    paused: bool = False
    success: int = 0
    failure: int = 0
    streak: int = 0
    used_today: int = 0
    day: str = ""
    cooldown_until: float = 0.0
    last_error: str = ""
    last_used_at: float = 0.0

    def available(self, now: float) -> bool:
        if not self.enabled or self.paused:
            return False
        if self.cooldown_until > now:
            return False
        if self.quota_daily and self.used_today >= self.quota_daily:
            return False
        return True

    def success_rate(self) -> float:
        # Laplace smoothing: a fresh channel is not "100% reliable".
        return (self.success + 1.0) / (self.success + self.failure + 2.0)

    def score(self, now: float) -> float:
        rate = self.success_rate()
        penalty = 0.0
        if self.streak >= 3:
            penalty += 0.15 * min(self.streak, 10)
        quota_bonus = 0.0
        if self.quota_daily:
            remaining = max(0, self.quota_daily - self.used_today) / self.quota_daily
            quota_bonus = 0.2 * remaining
        return self.weight * rate + quota_bonus - self.cost_per_call * 0.01 - penalty


class ChannelRegistry:
    def __init__(self, path: str | Path = ".handover/channels.json"):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    # ---------------------------------------------------------------- storage

    def load(self) -> dict[str, Channel]:
        if not self.path.exists():
            return {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        out: dict[str, Channel] = {}
        for item in raw.get("channels", []):
            try:
                ch = Channel(**item)
            except TypeError:
                continue
            out[ch.id] = ch
        self._reset_daily(out)
        return out

    def save(self, channels: dict[str, Channel]) -> None:
        payload = {"version": 1, "channels": [asdict(c) for c in channels.values()]}
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.path)

    def _reset_daily(self, channels: dict[str, Channel]) -> None:
        today = date.today().isoformat()
        for ch in channels.values():
            if ch.day != today:
                ch.day = today
                ch.used_today = 0

    # ---------------------------------------------------------------- API

    def add(self, channel_id: str, *, platform: str = "", account: str = "",
            device: str = "", weight: float = 1.0, cost_per_call: float = 0.0,
            quota_daily: int = 0) -> Channel:
        channels = self.load()
        ch = Channel(
            id=channel_id,
            platform=platform or channel_id.split(":")[0],
            account=account,
            device=device,
            weight=float(weight),
            cost_per_call=float(cost_per_call),
            quota_daily=int(quota_daily),
            day=date.today().isoformat(),
        )
        channels[channel_id] = ch
        self.save(channels)
        return ch

    def select(self, *, exclude: Iterable[str] = (), now: float | None = None) -> Channel | None:
        now = time.time() if now is None else now
        channels = self.load()
        excluded = set(exclude)
        best: Channel | None = None
        best_score = -math.inf
        for ch in channels.values():
            if ch.id in excluded or not ch.available(now):
                continue
            sc = ch.score(now)
            if sc > best_score:
                best, best_score = ch, sc
        return best

    def report(
        self,
        channel_id: str,
        ok: bool,
        *,
        rate_limited: bool = False,
        retry_after_s: float = 0.0,
        error: str = "",
        now: float | None = None,
    ) -> Channel | None:
        now = time.time() if now is None else now
        channels = self.load()
        ch = channels.get(channel_id)
        if ch is None:
            return None
        ch.last_used_at = now
        ch.used_today += 1
        if ok:
            ch.success += 1
            ch.streak = 0
            ch.last_error = ""
        else:
            ch.failure += 1
            ch.streak += 1
            ch.last_error = str(error)[:300]
        if rate_limited:
            # Never trust a local cooldown as the whole truth: the provider's
            # window may be longer. This is a local circuit breaker, not a
            # statement about the remote service.
            ch.cooldown_until = now + max(60.0, float(retry_after_s))
        self.save(channels)
        return ch

    def pause(self, channel_id: str, paused: bool = True) -> bool:
        channels = self.load()
        if channel_id not in channels:
            return False
        channels[channel_id].paused = paused
        self.save(channels)
        return True

    def enable(self, channel_id: str, enabled: bool = True) -> bool:
        channels = self.load()
        if channel_id not in channels:
            return False
        channels[channel_id].enabled = enabled
        self.save(channels)
        return True

    def usable(self, now: float | None = None) -> list[Channel]:
        now = time.time() if now is None else now
        return [c for c in self.load().values() if c.available(now)]
