import time
from full_cycle_app.translation.gemini.api.request_scheduler import ApiRequestScheduler

class RPMLimiter(ApiRequestScheduler):
    def __init__(self, rpm_limit: int):
        # Сохраняет legacy RPMLimiter API поверх нового async scheduler с patchable wall clock для старых тестов.
        super().__init__(rpm_limit, clock=lambda: time.time())
