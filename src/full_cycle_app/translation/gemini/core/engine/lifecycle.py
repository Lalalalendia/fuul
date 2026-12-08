from __future__ import annotations

from PyQt6 import QtCore
from PyQt6.QtCore import pyqtSlot
import threading


class LifecycleOperations:
    @pyqtSlot()
    def _start_timers(self):
        """Создает и запускает таймеры в своем собственном потоке."""
        # Создаем Ramp-up таймер
        self.ramp_up_timer = QtCore.QTimer()
        self.ramp_up_timer.timeout.connect(self._launch_next_from_ramp_up)
        # Создаем таймер-надзиратель
        self.session_monitor_timer = QtCore.QTimer()
        self.session_monitor_timer.timeout.connect(self._check_if_session_finished)
        self.session_monitor_timer.start(self.MONITOR_INTERVAL_MS)
        self.ramp_up_timer.start(self.RAMP_UP_INTERVAL_MS)
        self._post_event('log_message', {'message': "[MANAGER] Таймеры сессии активированы."})


    @pyqtSlot()
    def _stop_timers(self):
        """Останавливает таймеры в своем собственном потоке."""
        if hasattr(self, 'ramp_up_timer') and self.ramp_up_timer.isActive():
            self.ramp_up_timer.stop()
        if hasattr(self, 'session_monitor_timer') and self.session_monitor_timer.isActive():
            self.session_monitor_timer.stop()
        if not self.is_cancelled and not self.is_session_finishing:
            self._post_event('log_message', {'message': "[MANAGER] Таймеры сессии деактивированы."})


    @pyqtSlot()
    def log_thread_identity(self):
        """Выводит ID потока и регистрирует его как VIP."""
        ident = threading.get_ident()
        print(f"\n[SYSTEM] ⚙️ ENGINE THREAD ID: {ident}\n")
        # Регистрируем текущий поток (поток движка) как VIP для диагностики долгого владения.
        from full_cycle_app.translation.gemini.locking import PatientLock
        PatientLock.register_vip_thread(ident)


    @pyqtSlot()    
    def cleanup(self):
        # Останавливает timers и рассылает workers hard-stop до отсоединения engine от EventBus.
        self._stop_timers()
        self.is_cancelled = True
        if self.active_workers_map:
            self._post_event('stop_session_requested', {'reason': "Очистка приложения"})
        try:
            self.bus.event_posted.disconnect(self.on_event)
        except (TypeError, RuntimeError):
            pass
        self._terminate_all_workers()

