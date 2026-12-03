import time


def remaining(seconds):
    if seconds < 60:
        return f"около {max(1, round(seconds / 5)) * 5} с"
    minutes = max(1, round(seconds / 60))
    if minutes >= 60:
        return f"около {minutes // 60} ч {minutes % 60} мин"
    return f"около {minutes} мин"


class Progress:
    """Один формат событий для консоли и будущего обработчика сообщений Telegram."""
    def __init__(self, log, notify=None):
        self.log = log
        self.notify = notify or (lambda event: None)
        self.last_report = {}
        self.first_estimate = set()
        self.deadline = None

    def predict(self, seconds):
        self.deadline = time.monotonic() + seconds

    def update(self, stage, message, done=None, total=None, eta=None, throttle=False, clip_path=None):
        now = time.monotonic()
        first_eta = eta is not None and eta > 0 and stage not in self.first_estimate
        if throttle and not first_eta and now - self.last_report.get(stage, -1e9) < 4:
            return
        self.last_report[stage] = now
        if first_eta:
            self.first_estimate.add(stage)
        if stage == "render" and eta is not None:
            self.predict(eta)
        total_eta = max(0, round(self.deadline - now)) if self.deadline else None
        if stage == "ready":
            total_eta = 0
        event = {"stage": stage, "message": message, "done": done, "total": total,
                 "task_eta_seconds": total_eta, "eta_seconds": None if eta is None else max(0, round(eta))}
        if clip_path:
            event["clip_path"] = str(clip_path)
        self.notify(event)
        if eta is not None and eta > 0:
            message += " · осталось на этот этап " + remaining(eta)
        if total_eta and stage != "render":
            message += " · до готовности " + remaining(total_eta)
        self.log(message)
