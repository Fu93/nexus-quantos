"""Explicit review points for a simulated strategy pause. No calendar-based expiry."""
from collections import defaultdict


PERIODS = ("short", "mid", "long")


class BreakerReviews:
    def __init__(self, config, sessions):
        self.global_mode = config.cb_mode == "global"
        self.schedule = defaultdict(dict)
        self.start = defaultdict(int)
        self.audit = []
        self.blocked = set()
        valid = {"global"} if self.global_mode else set(PERIODS)
        for day, scope, note in config.breaker_reviews:
            if (not config.enable_circuit_breaker or day not in sessions or scope not in valid
                    or not isinstance(note, str) or not note.strip() or scope in self.schedule[day]):
                raise ValueError("A review requires a unique session, enabled scope and rationale")
            self.schedule[day][scope] = note.strip()

    def evaluate(self, day, trades):
        from taiwan_strategy.risk.decay_monitor import DecayMonitor
        monitor = DecayMonitor()
        states = {}
        for scope in (("global",) if self.global_mode else PERIODS):
            sample = [t for t in trades[self.start[scope]:] if self.global_mode or t.period == scope]
            state = monitor.evaluate_circuit_breaker(sample)
            note = self.schedule.get(day, {}).get(scope)
            if note:
                if scope not in self.blocked or not state["is_triggered"]:
                    raise ValueError("Cannot reopen a scope without a prior, still active pause")
                self.audit.append({"day": day, "scope": scope, "reason": note,
                                   "last_exit": sample[-1].exit_date, "sample_size": state["sample_size"]})
                self.start[scope] = len(trades)
                state = monitor.evaluate_circuit_breaker([])
            if state["is_triggered"]:
                self.blocked.add(scope)
            else:
                self.blocked.discard(scope)
            states[scope] = state
        return dict.fromkeys(PERIODS, states["global"]) if self.global_mode else states
