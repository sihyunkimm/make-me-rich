from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Callable


class ScheduleError(ValueError):
    pass


@dataclass(frozen=True)
class ScheduleSettings:
    timezone_name: str
    times: tuple[str, ...]
    weekdays: tuple[int, ...]
    poll_interval_seconds: int

    @classmethod
    def from_toml(cls, path: Path) -> "ScheduleSettings":
        try:
            content = tomllib.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, tomllib.TOMLDecodeError) as exc:
            raise ScheduleError(f"스케줄 설정을 읽을 수 없습니다: {path}") from exc

        schedule = content.get("schedule")
        if not isinstance(schedule, dict):
            raise ScheduleError("스케줄 설정에 [schedule] 섹션이 필요합니다.")

        timezone_name = str(schedule.get("timezone") or "Asia/Seoul")
        if timezone_name not in {"Asia/Seoul", "UTC"}:
            raise ScheduleError(f"지원하지 않는 시간대입니다: {timezone_name}")

        raw_times = schedule.get("times")
        if not isinstance(raw_times, list) or not raw_times:
            raise ScheduleError("스케줄 times에는 실행 시각이 하나 이상 필요합니다.")
        times = tuple(str(value) for value in raw_times)
        for value in times:
            try:
                datetime.strptime(value, "%H:%M")
            except ValueError as exc:
                raise ScheduleError(f"실행 시각은 HH:MM 형식이어야 합니다: {value}") from exc

        raw_weekdays = schedule.get("weekdays", [1, 2, 3, 4, 5])
        if (
            not isinstance(raw_weekdays, list)
            or not raw_weekdays
            or any(not isinstance(value, int) or value < 1 or value > 7 for value in raw_weekdays)
        ):
            raise ScheduleError("weekdays는 1(월요일)부터 7(일요일) 사이여야 합니다.")

        poll_interval = schedule.get("poll_interval_seconds", 30)
        if not isinstance(poll_interval, int) or poll_interval < 5 or poll_interval > 60:
            raise ScheduleError("poll_interval_seconds는 5초에서 60초 사이여야 합니다.")

        return cls(
            timezone_name=timezone_name,
            times=tuple(sorted(set(times))),
            weekdays=tuple(sorted(set(raw_weekdays))),
            poll_interval_seconds=poll_interval,
        )

    @property
    def timezone(self) -> tzinfo:
        if self.timezone_name == "Asia/Seoul":
            return timezone(timedelta(hours=9), name="Asia/Seoul")
        return timezone.utc

    def next_run(self, now: datetime | None = None) -> datetime:
        current = (now or datetime.now(timezone.utc)).astimezone(self.timezone)
        parsed_times = [time.fromisoformat(value) for value in self.times]
        for offset in range(8):
            date = current.date() + timedelta(days=offset)
            if date.isoweekday() not in self.weekdays:
                continue
            for run_time in parsed_times:
                candidate = datetime.combine(date, run_time, self.timezone)
                if candidate > current:
                    return candidate
        raise ScheduleError("다음 실행 시각을 계산할 수 없습니다.")

    def due_slot(self, now: datetime | None = None) -> str | None:
        current = (now or datetime.now(timezone.utc)).astimezone(self.timezone)
        if current.isoweekday() not in self.weekdays:
            return None
        value = current.strftime("%H:%M")
        if value not in self.times:
            return None
        return f"{current.date().isoformat()}@{value}"


@dataclass
class ShadowScheduler:
    settings: ScheduleSettings
    _last_slot: str | None = field(default=None, init=False)

    def run_pending(
        self,
        now: datetime,
        callback: Callable[[], None],
    ) -> bool:
        slot = self.settings.due_slot(now)
        if not slot or slot == self._last_slot:
            return False
        self._last_slot = slot
        callback()
        return True


def schedule_status(
    path: Path,
    now: datetime | None = None,
) -> dict[str, object]:
    if not path.exists():
        return {"configured": False}
    try:
        settings = ScheduleSettings.from_toml(path)
    except ScheduleError as exc:
        return {"configured": False, "error": str(exc)}
    return {
        "configured": True,
        "timezone": settings.timezone_name,
        "times": list(settings.times),
        "weekdays": list(settings.weekdays),
        "next_run_at": settings.next_run(now).isoformat(),
    }
