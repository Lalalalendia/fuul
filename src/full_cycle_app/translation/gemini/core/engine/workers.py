from __future__ import annotations

from PyQt6 import QtCore
from ...core.workers import UniversalWorker
from PyQt6.QtCore import pyqtSlot
import sqlite3
import uuid


class WorkersOperations:
    def _launch_next_from_ramp_up(self):
        # Проверяем, есть ли вообще задачи, прежде чем что-то запускать
        if not self.task_manager:
            self.ramp_up_timer.stop()
            return
        executable_getter = getattr(self.task_manager, 'has_executable_work', None)
        has_work = executable_getter() if callable(executable_getter) else self.task_manager.has_pending_tasks()
        if not has_work:
            self.ramp_up_timer.stop()
            self._post_event('log_message', {'message': "[RAMP-UP] Задачи закончились. Плавный запуск остановлен."})
            return
        num_instances_limit = self.session_settings.get('num_instances', 1)
        if self.is_cancelled or len(self.active_workers_map) >= num_instances_limit or self.is_session_finishing:
            self.ramp_up_timer.stop()
            if not self.is_cancelled and not self.is_session_finishing:
                self._post_event('log_message', {'message': "[RAMP-UP] Все запланированные воркеры запущены."})
            return
        # Извлекаем реальные API-ключи по ID активных воркеров из keys_map.
        current_active_keys = [
            self.keys_map.get(w_id)
            for w_id in self.active_workers_map 
            if w_id in self.keys_map
        ]
        self.api_key_manager.update_active(current_active_keys)     
        key_to_launch = self.api_key_manager.get_next_available_key()
        if key_to_launch:
            self._launch_worker(key_to_launch)
        else:
            self.ramp_up_timer.stop() # Ключи кончились
            self._post_event('log_message', {'message': "[RAMP-UP] Доступные ключи закончились."})


    def _launch_worker(self, api_key: str):
        # Создает UniversalWorker и запускает его через daemon executor без process-exit join.
        current_worker_id = self.keys_map.get(api_key)
        if self.is_cancelled or self.is_session_finishing or (current_worker_id and current_worker_id in self.active_workers_map):
            return
        worker_params = self.session_settings.copy()
        # Получаем полный список ключей сессии для проверки коллизий
        all_session_keys = self.session_settings.get('api_keys', [])
        # Генерируем UUID, которого нет ни в карте (активные ID/ключи), 
        # ни в исходном списке ключей (даже если они еще не в карте)
        while True:
            candidate_uuid = str(uuid.uuid4())
            if candidate_uuid not in self.keys_map and candidate_uuid not in all_session_keys:
                uuid_worker = candidate_uuid
                break
        self.keys_map.update({uuid_worker: api_key})
        self.keys_map.update({api_key: uuid_worker})
        self.api_key_manager.update_map(self.keys_map)
        worker_params.update({
            'api_provider_name': self.session_settings.get('provider'),
            'client_map': {api_key: type('obj', (object,), {'api_key': api_key})()},
            'worker_id': uuid_worker,
            'api_key': api_key,
            'session_id': self.session_id,
            'api_key_manager': self.api_key_manager,
            'task_manager': self.task_manager,
            'context_manager': self.context_manager,
            'chunk_assembler': self.chunk_assembler,
            'settings_manager': self.settings_manager,
            'project_manager': self.project_manager,
            'run_diagnostics': self.run_diagnostics,
        })
        worker = UniversalWorker(**worker_params)
        future = self.executor.submit(worker.run)
        self.active_workers_map[uuid_worker] = future
        worker_session = self.session_id
        future.add_done_callback(
            lambda f, key=uuid_worker, session=worker_session: self._worker_finished_signal.emit(key, f, session)
        )
        self._post_event('log_message', {'message': f"[MANAGER] Воркер …{uuid_worker[-4:]} для ключа …{api_key[-4:]} запущен в пуле."})


    @pyqtSlot(str, object, str)
    def _on_worker_finished(self, worker_id, future, worker_session):
        # Обрабатывает terminal Future только в той сессии, которая действительно запустила worker-а.
        try:
            future.result()
        except Exception:
            pass
        if worker_session != self.session_id:
            self.shutting_down_workers.discard(worker_id)
            return
        if self.task_manager:
            try:
                self.task_manager.rescue_task_by_worker_id(worker_id)
            except Exception as e:
                self._post_event('log_message', {'message': f"[MANAGER_ERROR] Не удалось спасти задачи воркера …{worker_id[-4:]}: {e}"})
        current_active_future = self.active_workers_map.get(worker_id)
        worker_key = self.keys_map.get(worker_id)
        if current_active_future == future:
            self._post_event('log_message', {'message': f"[MANAGER] Воркер …{worker_id[-4:]} завершил работу."})
            del self.active_workers_map[worker_id]
            if worker_key and self.api_key_manager:
                self.api_key_manager.release_key(worker_key)
        else:
            self._post_event('log_message', {'message': f"[MANAGER] 💀 Поток воркера …{worker_id[-4:]} окончательно остановился."})
            self.active_workers_map.pop(worker_id, None)
        if worker_key:
            if self.keys_map.get(worker_key) == worker_id:
                del self.keys_map[worker_key]
            self.keys_map.pop(worker_id, None)
            if self.api_key_manager:
                self.api_key_manager.update_map(self.keys_map)
        self.shutting_down_workers.discard(worker_id)
        if self.is_session_finishing:
            if not self.active_workers_map:
                self._finalize_end_session()
            return
        if not self._try_launch_replacement():
            self._check_if_session_finished()


    def _fresh_pool_keys(self) -> list[str]:
        # Возвращает persistent provider keys, которые не участвовали в текущей session и ещё имеют доступный RPD budget.
        if not self.api_key_manager or not self.settings_manager:
            return []
        settings = getattr(self, 'session_settings', {}) or {}
        provider = settings.get('provider')
        model_id = (settings.get('model_config') or {}).get('id') or getattr(self, 'model_id', None)
        current_keys = set(settings.get('api_keys') or getattr(self.api_key_manager, 'api_keys', []) or [])
        try:
            key_statuses = self.settings_manager.load_key_statuses()
        except Exception:
            return []
        candidates = [
            str(key_info.get('key') or '')
            for key_info in key_statuses
            if isinstance(key_info, dict)
            and key_info.get('provider', 'gemini') == provider
            and key_info.get('key')
            and key_info.get('key') not in current_keys
            and getattr(self.settings_manager, 'is_key_auth_usable', lambda _info: True)(key_info)
            and not self.settings_manager.is_key_limit_active(key_info, model_id)
        ]
        candidates = list(dict.fromkeys(key for key in candidates if key))
        snapshot_getter = getattr(self.settings_manager, 'get_remaining_request_budget_snapshot', None)
        remaining_by_key = snapshot_getter(candidates, model_id, settings.get('rpd_limit', 0)) if callable(snapshot_getter) and candidates else None
        if not isinstance(remaining_by_key, dict):
            return candidates
        return [
            key for key in candidates
            if remaining_by_key.get(key) is None or int(remaining_by_key.get(key) or 0) > 0
        ]


    def _offer_key_replenishment(self) -> bool:
        # Не завершает queue при полном exhaustion, если в persistent пуле есть ещё свежие keys: UI получает один запрос на подтверждение.
        if self._awaiting_key_replenishment:
            return True
        candidates = self._fresh_pool_keys()
        if not candidates:
            return False
        self._awaiting_key_replenishment = True
        tails = [f"…{key[-4:]}" if len(key) > 4 else key for key in candidates]
        self._post_event('log_message', {
            'message': f"[KEY-POOL] Все ключи текущей сессии исчерпаны. В свободном пуле доступно ещё {len(candidates)}; ожидаю решение пользователя."
        })
        self._post_event('api_key_replenishment_requested', {
            'available_count': len(candidates),
            'api_keys': candidates,
            'key_tails': tails,
            'pending_tasks': int((self.task_manager.get_execution_summary() or {}).get('active_tasks', 0) or 0) if self.task_manager else 0,
        })
        return True


    def _try_auto_add_recovery_key(self):
        # Добавляет не более configured числа fresh provider keys только ради pending recovery checkpoint и не меняет num_instances.
        if not getattr(self, 'session_id', None) or getattr(self, 'is_cancelled', False) or getattr(self, 'is_session_finishing', False):
            return False
        settings = getattr(self, 'session_settings', {}) or {}
        if not settings.get('auto_recovery_keys_enabled', False):
            return False
        try:
            limit = max(0, int(settings.get('auto_recovery_key_limit', 1) or 0))
        except (TypeError, ValueError):
            limit = 0
        if int(getattr(self, 'auto_recovery_keys_added', 0) or 0) >= limit:
            return False
        pending_task_infos = self._pending_task_infos()
        has_recovery = False
        for _, payload in pending_task_infos:
            if not payload:
                continue
            metadata_index = 3 if payload[0] == 'epub' else 8 if payload[0] == 'epub_chunk' else None
            if metadata_index is None or len(payload) <= metadata_index or not isinstance(payload[metadata_index], dict):
                continue
            checkpoint = payload[metadata_index].get('recovery_checkpoint')
            if isinstance(checkpoint, dict) and checkpoint.get('mode') in {'local_repair', 'unit_json_repair', 'split'}:
                has_recovery = True
                break
        if not has_recovery or self.api_key_manager.has_idle_keys():
            return False
        provider = settings.get('provider')
        model_id = (settings.get('model_config') or {}).get('id') or getattr(self, 'model_id', None)
        current_keys = list(dict.fromkeys(settings.get('api_keys') or getattr(self.api_key_manager, 'api_keys', []) or []))
        current_key_set = set(current_keys)
        key_statuses = self.settings_manager.load_key_statuses()
        candidates = [
            key_info.get('key')
            for key_info in key_statuses
            if isinstance(key_info, dict)
            and key_info.get('provider', 'gemini') == provider
            and key_info.get('key')
            and key_info.get('key') not in current_key_set
            and getattr(self.settings_manager, 'is_key_auth_usable', lambda _info: True)(key_info)
            and not self.settings_manager.is_key_limit_active(key_info, model_id)
        ]
        snapshot_getter = getattr(self.settings_manager, 'get_remaining_request_budget_snapshot', None)
        remaining_by_key = snapshot_getter(candidates, model_id, settings.get('rpd_limit', 0)) if callable(snapshot_getter) and candidates else None
        selected_key = next(
            (key for key in candidates if not isinstance(remaining_by_key, dict) or remaining_by_key.get(key) is None or int(remaining_by_key[key]) > 0),
            None,
        )
        if not selected_key:
            return False
        added_keys = self.api_key_manager.add_keys([selected_key])
        if not added_keys:
            return False
        current_keys.extend(added_keys)
        settings['api_keys'] = current_keys
        self.auto_recovery_keys_added = int(getattr(self, 'auto_recovery_keys_added', 0) or 0) + len(added_keys)
        if getattr(self, 'executor', None):
            self.executor.grow(len(current_keys))
        self._post_event('log_message', {
            'message': f"[RECOVERY-KEY] Добавлен 1 fresh key …{selected_key[-4:]} для завершения recovery; normal worker limit остается {settings.get('num_instances', 1)}."
        })
        self._try_launch_replacement()
        return True


    def _try_launch_replacement(self):
        # Планирует не более одного допустимого replacement slot для текущей сессии.
        if self.is_cancelled or self.is_session_finishing:
            self.session_monitor_timer.stop()
            return False
        if not self.task_manager:
            return False
        executable_getter = getattr(self.task_manager, 'has_executable_work', None)
        has_work = executable_getter() if callable(executable_getter) else self.task_manager.has_pending_tasks()
        if not has_work:
            return False
        num_instances_limit = self.session_settings.get('num_instances', 1)
        # FIX: Учитываем не только живых, но и тех, кто уже "на подходе" (в таймере)
        num_truly_active = (len(self.active_workers_map) - len(self.shutting_down_workers)) + self.pending_launches
        # Если у нас уже полный комплект (активных + ожидающих запуска), ничего не делаем
        if num_truly_active >= num_instances_limit:
            return False
        # 1. Запрашиваем ключ.
        key_to_launch = self.api_key_manager.get_next_available_key()
        if key_to_launch:
            # 2. ПРОВЕРКА НА КОНФЛИКТ (Ротация на том же ключе)
            if self.keys_map.get(key_to_launch) and self.keys_map.get(key_to_launch) in self.active_workers_map:
                if self.keys_map.get(key_to_launch) in self.shutting_down_workers:
                    self._post_event('log_message', {'message': f"[MANAGER] ♻️ Ротация: Запускаю свежую замену для ключа …{key_to_launch[-4:]}, пока старый воркер завершается."})
                    # ХИТРОСТЬ: Удаляем сразу, запускаем сразу. Таймер не нужен.
                    old_future = self.active_workers_map.pop(self.keys_map.get(key_to_launch))
                    self.shutting_down_workers.discard(self.keys_map.get(key_to_launch))
                    self._launch_worker(key_to_launch)
                    return True
                else:
                    return False
            # 3. Обычный запуск (ключ свободен)
            self._post_event('log_message', {'message': f"[MANAGER] 🚀 Запуск дополнительного воркера для ключа: …{key_to_launch[-4:]}"})
            # FIX: Инкрементируем счетчик ожидающих, чтобы следующий вызов (например, от on_worker_finished)
            # знал, что слот уже занят этим запланированным запуском.
            self.pending_launches += 1
            worker_session = self.session_id
            QtCore.QTimer.singleShot(
                self.RAMP_UP_INTERVAL_MS,
                lambda key=key_to_launch, session=worker_session: self._finalize_scheduled_launch(key, session)
            )
            return True
        return self._try_auto_add_recovery_key()


    def _terminate_all_workers(self):
        # Закрывает прием новых worker jobs и немедленно отсоединяет runtime без неограниченного join.
        executor = self.executor
        if not executor:
            return
        self._post_event('log_message', {'message': "[MANAGER] Остановка worker runtime без блокирующего ожидания..."})
        executor.shutdown(wait=False, cancel_futures=True)
        self.executor = None
        self.active_workers_map.clear()
        self.keys_map.clear()
        self.shutting_down_workers.clear()
        self.pending_launches = 0
        if self.api_key_manager:
            self.api_key_manager.update_map(self.keys_map)
        self._post_event('log_message', {'message': "[MANAGER] Worker runtime отсоединен; running daemon workers завершаются по stop/cancel сигналу."})
        self.bus.pop_data("current_active_session", None)


    def _check_if_session_finished(self):
        # Доводит newly-created pending verify candidates до service queue перед terminal session outcome.
        if self.is_session_finishing or not self.task_manager or not self.api_key_manager:
            return
        self.api_key_manager.update_map(self.keys_map)
        try:
            queue_finished = self.task_manager.is_finished()
        except sqlite3.OperationalError as exc:
            # Session-finalization is advisory and will be checked again on the
            # next task/worker event.  A transient SQLite lock must never escape
            # the event handler and terminate the desktop process.
            if 'locked' in str(exc).lower() or 'busy' in str(exc).lower():
                self._post_event('log_message', {
                    'message': f'[QUEUE] Проверка завершения отложена: SQLite временно занят ({exc}).'
                })
                return
            raise
        if queue_finished:
            added = self._enqueue_pending_repair_verifications()
            if added:
                self._post_event('log_message', {'message': f'[QUALITY] Добавлено pending repair verify tasks: {added}.'})
                self._try_launch_replacement()
                return
            self._post_event('log_message', {'message': '[MANAGER] Execution queue завершена; формирую независимый quality итог.'})
            self._end_session('Execution queue завершена')
            return
        if self.active_workers_map:
            return
        if self.is_managed_mode():
            if not self.api_key_manager.has_non_exhausted_keys():
                if self._offer_key_replenishment():
                    return
                self._post_event('log_message', {'message': '[MANAGER] ТУПИК: Оркестратор активен, но все ключи исчерпаны и свободных ключей в persistent пуле нет.'})
                self._end_session('Все API ключи исчерпаны')
            return
        if not self.api_key_manager.has_non_exhausted_keys():
            if self._offer_key_replenishment():
                return
            self._post_event('log_message', {'message': '[MANAGER] РАБОТА ОСТАНОВЛЕНА: задачи есть, все ключи исчерпаны и свободных ключей в persistent пуле нет.'})
            self._end_session('Все API ключи исчерпаны')
        else:
            self._try_launch_replacement()

