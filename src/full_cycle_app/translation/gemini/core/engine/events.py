from __future__ import annotations

from PyQt6 import QtCore
from PyQt6.QtCore import pyqtSlot
import time


class EventsOperations:
    def _post_event(self, name: str, data: dict = None):
        # Публикует engine event и одновременно пишет его в постоянный session diagnostics archive.
        event = {
            'event': name,
            'source': 'TranslationEngine',
            'session_id': self.session_id,
            'data': data or {}
        }
        if self.run_diagnostics:
            self.run_diagnostics.record_event(event)
        self.bus.event_posted.emit(event)


    @pyqtSlot(dict)
    def on_event(self, event: dict):
        # Обрабатывает только события, относящиеся к текущей session identity.
        event_name = event.get('event')
        source = event.get('source', 'unknown')
        data = event.get('data', {})
        if event_name == 'cleanup_requested':
            self.cleanup()
            return
        event_session = event.get('session_id')
        # --- ЦЕНТРАЛИЗОВАННАЯ ПРОВЕРКА "ЗОМБИ" ВОРКЕРОВ ---
        if 'worker' in source:
            worker_id = source.replace('worker_', '', 1)
            worker_key = self.keys_map.get(worker_id) 
            # Если ID сессии события не совпадает с текущей активной сессией.
            if event_session != self.session_id and self.session_id is not None:
                # Отправляем команду на уничтожение воркера из старой сессии.
                self.bus.event_posted.emit({
                    'event': 'stop_session_requested', 'source': 'TranslationEngine',
                    'session_id': event_session, 'data': {'reason': "Уничтожение Зомби Воркера"}
                })
                return
            # Событие легитимно, только если воркер известен и активен.
            if not worker_key or worker_id not in self.active_workers_map:
                return
            # Если событие принесло ключ, он ДОЛЖЕН совпадать.
            worker_key_from_event = event.get('worker_key')
            if worker_key_from_event and worker_key_from_event != worker_key:
                return
        # --- КОНЕЦ ПРОВЕРКИ ---
        if event_name == 'start_session_requested':
            if self.is_starting or self.session_id is not None:
                self._post_event('log_message', {'message': "[ENGINE-WARN] Получена команда на старт, но сессия уже запускается или активна. Команда проигнорирована."})
                return
            self.is_starting = True
            settings = data.get('settings', {})
            if settings: self.apply_and_start_session(settings)
            else: self.is_starting = False
            return
        if event_name == 'live_session_capacity_update':
            if not self.session_id or event_session != self.session_id:
                return
            self.apply_live_capacity_update(
                data.get('api_keys', []),
                data.get('num_instances', 1),
                data.get('provider'),
            )
            return
        if event_name == 'key_replenishment_declined':
            if not self.session_id or event_session != self.session_id:
                return
            if self._awaiting_key_replenishment:
                self._awaiting_key_replenishment = False
                self._post_event('log_message', {'message': '[KEY-POOL] Пользователь отказался подключать свободные ключи. Завершаю сессию как incomplete.'})
                self._end_session('Все API ключи исчерпаны')
            return
        if event_name in {'manual_stop_requested', 'soft_stop_requested'}:
            if not self.session_id:
                return
            if event_session is not None and event_session != self.session_id:
                return
        if event_name == 'manual_stop_requested':
            self.cancel_translation(reason="Остановлено пользователем")
            return
        if event_name == 'recovery_circuit_open':
            # Останавливает всю session, чтобы engine не перезапускал новые keys поверх сохраненного anomalous debt.
            if self.session_id and event_session == self.session_id and not self.is_session_finishing:
                self._post_event('log_message', {
                    'message': (
                        '[MANAGER] Recovery circuit открыт; сессия остановлена до анализа. '
                        f"translation={data.get('translation_requests', 0)}, "
                        f"alignment={data.get('alignment_requests', 0)}, "
                        f"missing={data.get('missing_requests', 0)}."
                    )
                })
                self._end_session('Recovery circuit открыт: аномальный расход recovery requests')
            return
        if event_name == 'soft_stop_requested':
            if self.task_manager:
                # ВЫЗЫВАЕМ НОВЫЙ МЕТОД "ЗАМОРОЗКИ"
                held_count = self.task_manager.hold_all_pending_tasks()
                if held_count > 0:
                    self._post_event('log_message', {
                        'message': f"Плавная остановка: {held_count} задач 'заморожено'. Ожидание завершения активных воркеров..."
                    })
                # Отправляем "пульс", чтобы UI обновился и показал "замороженные" задачи
            return
        # Обработка "красных" и "желтых" карточек
        if event_name == 'temporary_limit_warning_received' and 'worker' in source:
            now = time.time()
            last_time = self.last_warning_times.get(worker_key, 0)
            if now - last_time < 1.0:
                return 
            self.last_warning_times[worker_key] = now
            data = event.get('data', {})
            model_id = data.get('model_id', "Unknown")
            delay = data.get('delay_seconds', 61)
            original_exception = data.get('original_exception')
            # --- НОВАЯ ЛОГИКА ОПРЕДЕЛЕНИЯ СТРАТЕГИИ ---
            pool_stats = self.api_key_manager.get_status_counts()
            reserve_count = pool_stats['reserve']
            active_count = pool_stats['active']
            # Если ключей в резерве больше, чем активных в данный момент — мы богаты, можем увольнять
            has_plenty_resource = reserve_count > active_count
            if has_plenty_resource:
                # Строгий режим: заменяем при 75% порога паузы или 2-й желтой карточке
                is_long_pause = delay >= self.LONG_PAUSE_THRESHOLD_SECONDS * 0.75
                has_bad_history = self.key_warning_counters.get(worker_key, 0) >= 2
            else:
                # Бережливый режим: терпим до полной минуты или накопления критических штрафов
                is_long_pause = delay >= self.LONG_PAUSE_THRESHOLD_SECONDS
                has_bad_history = self.key_warning_counters.get(worker_key, 0) >= (0.3 * self.MAX_REPEATED_WAITS)
            # ------------------------------------------
            was_exhausted = self._apply_warning_penalty(worker_id, model_id, penalty_points=1, worker_session=event_session)
            # Сценарий 1: Кандидат на увольнение
            if is_long_pause and has_bad_history:
                # Если ресурс есть (любой резерв > 0), инициируем ротацию
                if pool_stats['reserve'] > 0:
                    self._post_event('log_message', {
                        'message': f"[MANAGER] ❗ Ключ …{worker_key[-4:]} сбоит. Ресурс позволяет ротацию ({reserve_count} в резерве). Увольняю."
                    })
                    if not was_exhausted:
                        payload = {
                            "type": "temporary_pause",
                            "exception": original_exception or Exception(f"Strategic rotation due to RPM.")
                        }
                        self._handle_fatal_error(worker_id, payload, worker_session=event_session)
                elif self.key_warning_counters.get(worker_key, 0) >= self.MAX_REPEATED_WAITS:
                    # Резерва нет, но превышен абсолютный лимит терпения
                    self._post_event('log_message', {
                        'message': f"[MANAGER] ❗ Ключ …{worker_key[-4:]} исчерпал лимит попыток. Увольняю, несмотря на отсутствие замены."
                    })
                    if not was_exhausted:
                        payload = {"type": "temporary_pause", "exception": original_exception}
                        self._handle_fatal_error(worker_id, payload, worker_session=event_session)
                else:
                    # Резерва нет и лимит не крайний — продолжаем работать
                    self._post_event('log_message', {
                        'message': f"[MANAGER] ⚠️ Ключ …{worker_key[-4:]} сбоит, но резерв пуст. Ключ остается в строю."
                    })
            # Сценарий 2: Просто предупреждение
            else:
                if is_long_pause:
                     self._post_event('log_message', {
                        'message': f"[MANAGER] 🟡 Ключ …{worker_key[-4:]} на паузе. (Резерв: {reserve_count}, Режим: {'Агрессивный' if has_plenty_resource else 'Щадящий'})"
                    })
        elif event_name == 'api_connection_healthy' and 'worker' in source:
            self._reset_key_warning_counter(worker_id)
        elif event_name == 'fatal_error' and 'worker' in source:
            self._handle_fatal_error(worker_id, data.get('payload'), worker_session=event_session)
        if event_session == self.session_id:
            if event_name == 'task_finished':
                self._record_session_task_result(data)
            elif event_name == 'assembly_finished':
                chapter_path = data.get('original_chapter_path')
                if chapter_path:
                    self._session_chapter_results[str(chapter_path).replace('\\', '/')] = 'completed'
        events_that_change_state = {
            'task_finished', 'assembly_finished', 'fatal_error', 'tasks_added'
        }
        if event_name in events_that_change_state:
            if event_name == 'tasks_added' and self.session_id and not self.is_cancelled and not self.is_session_finishing:
                target_workers = self.session_settings.get('num_instances', 1)
                if len(self.active_workers_map) < target_workers and self.api_key_manager and self.api_key_manager.has_idle_keys():
                    if not self.ramp_up_timer.isActive():
                        self.ramp_up_timer.start(self.RAMP_UP_INTERVAL_MS)
            QtCore.QTimer.singleShot(1000, 
                                     lambda: self._check_if_session_finished())


    def _finalize_scheduled_launch(self, key, worker_session):
        # Завершает только scheduled launch той сессии, которая его создала.
        if worker_session != self.session_id or self.is_cancelled or self.is_session_finishing:
            return
        if not self.api_key_manager or key not in self.api_key_manager.api_keys:
            return
        if self.pending_launches > 0:
            self.pending_launches -= 1
        if not self.task_manager:
            self.api_key_manager.release_key(key)
            return
        executable_getter = getattr(self.task_manager, 'has_executable_work', None)
        has_work = executable_getter() if callable(executable_getter) else self.task_manager.has_pending_tasks()
        if not has_work:
            self.api_key_manager.release_key(key)
            return
        self._launch_worker(key)


    def _apply_warning_penalty(self, worker_id: str, model_id: str = "Unknown",
                            penalty_points: int = 1, worker_session=None) -> bool:
        """
        Начисляет штрафные баллы ключу.
        Если установлен лимит RPD, и текущее использование ключа > 90% от RPD,
        то ЛЮБОЕ предупреждение немедленно помечает ключ как Exhausted (красный).
        """
        if worker_id not in self.active_workers_map:
            return False  # Воркер уже ушел
        if not worker_session:
            worker_session = self.session_id
        worker_key = self.keys_map.get(worker_id)
        if not worker_key:
            return False
        # --- RPD PROTECTION LOGIC ---
        rpd_limit = self.session_settings.get('rpd_limit', 0)
        # ВАЖНО: выбираем model_id для подсчета корректно
        model_id_for_count = None
        if model_id and model_id != "Unknown":
            model_id_for_count = model_id
        else:
            model_id_for_count = getattr(self, "model_id", None)
        if rpd_limit > 0:
            key_info = self.settings_manager.get_key_info(worker_key)
            if key_info:
                # Если model_id_for_count None, get_request_count может вернуть 0
                # => защита RPD будет бесполезна. Лучше явно отработать этот случай.
                if not model_id_for_count:
                    self._post_event('log_message', {
                        'message': f"[MANAGER-RPD] ⚠️ Не удалось определить model_id для подсчета расхода ключа …{worker_key[-4:]}."
                    })
                else:
                    current_count = self.settings_manager.get_request_count(key_info, model_id_for_count)
                    threshold = rpd_limit * 0.90
                    if current_count >= threshold:
                        self._post_event('log_message', {
                            'message': f"[MANAGER-RPD] ⛔ Ключ …{worker_key[-4:]} получил ошибку при высоком расходе ({current_count}/{rpd_limit}). Моментальное списание."
                        })
                        fake_exception = Exception(
                            f"RPD Risk Threshold triggered ({current_count} >= {int(threshold)})."
                        )
                        payload = {"type": "quota_exceeded", "model_id": model_id_for_count, "exception": fake_exception}
                        event = {
                            'event': "fatal_error",
                            'source': f'worker_{worker_id}',
                            'worker_key': worker_key,
                            'session_id': worker_session,
                            'data': {'payload': payload}
                        }
                        self.bus.event_posted.emit(event)
                        return True
        # ----------------------------
        # ВАЖНО: штрафы копим по КЛЮЧУ, а не по worker_id
        counter_key = worker_key
        current_warnings = self.key_warning_counters.get(counter_key, 0) + penalty_points
        self.key_warning_counters[counter_key] = current_warnings
        log_message_penalty = f"+{penalty_points} штрафных балла" if penalty_points > 1 else "желтую карточку"
        self._post_event('log_message', {
            'message': f"[MANAGER-WARN] 🟡 Ключ …{worker_key[-4:]} получил {log_message_penalty} ({current_warnings}/{self.MAX_REPEATED_WAITS})."
        })
        if current_warnings >= self.MAX_REPEATED_WAITS:
            self._post_event('log_message', {
                'message': f"[FATAL] ⛔ Ключ …{worker_key[-4:]} набрал максимальное количество штрафов. Считаем квоту исчерпанной."
            })
            fake_exception = Exception("Warning limit exceeded.")
            payload = {"type": "quota_exceeded", "model_id": model_id_for_count or model_id, "exception": fake_exception}
            event = {
                'event': "fatal_error",
                'source': f'worker_{worker_id}',
                'worker_key': worker_key,
                'session_id': worker_session,
                'data': {'payload': payload}
            }
            self.bus.event_posted.emit(event)
            return True
        return False


    def _reset_key_warning_counter(self, worker_id: str):
        """Сбрасывает счетчик предупреждений для указанного ключа."""
        worker_key = self.keys_map.get(worker_id)
        if not worker_key:
            return
        if self.key_warning_counters.get(worker_key, 0) > 0:
            self.key_warning_counters[worker_key] = 0
            self._post_event('log_message', {
                'message': f"[MANAGER] ✅ Ключ …{worker_key[-4:]} подтвердил работоспособность. Счетчик предупреждений сброшен."
            })


    def _handle_fatal_error(self, worker_id: str, payload: dict, worker_session=None):
        # Обрабатывает fatal-событие только в рамках worker/session lifecycle authority.
        if worker_id not in self.active_workers_map:
            self._post_event('log_message', {'message': f"[FATAL][IGNORED] worker …{worker_id[-4:]} не найден в active_workers_map"})
            return
        if worker_id in self.shutting_down_workers:
            self._post_event('log_message', {'message': f"[FATAL][IGNORED] worker …{worker_id[-4:]} уже в shutting_down_workers"})
            return
        if not worker_session:
            worker_session = self.session_id
        # Извлекаем данные из payload, который приходит от ErrorAnalyzer
        error_type = payload.get("type") if payload else "unknown"
        original_exception = payload.get("exception") if payload else None
        # Формируем сообщение с причиной, если она есть
        reason_text = ""
        if original_exception:
            # `str(original_exception)` вернет сообщение, с которым было создано исключение
            reason_text = f" Причина: {str(original_exception)}"
        if error_type == 'geoblock':
            self._post_event('log_message', {'message': f"[FATAL] Обнаружена блокировка по геолокации!{reason_text}"})
            self.cancel_translation(reason=f"Блокировка по геолокации.{reason_text}")
            self._post_event('geoblock_detected')
            return
        if error_type == 'model_not_found':
            log_message = f"[FATAL] Нет Доступа.{reason_text}"
            cancellation_reason = f"Доступ.{reason_text}"
            self._post_event('log_message', {'message': log_message})
            # Просто останавливаем сессию, без дополнительного события для UI
            self.cancel_translation(reason=cancellation_reason)
            return
        if error_type == 'provider_request':
            log_message = (
                f"[FATAL] Gemini отклонил конфигурацию запроса.{reason_text} "
                "Ротация API-ключей остановлена: смена ключа такую ошибку не исправит."
            )
            self._post_event('log_message', {'message': log_message})
            self.cancel_translation(reason=f"Ошибка конфигурации Gemini request.{reason_text}")
            return
        worker_key = self.keys_map.get(worker_id)
        if worker_key and self.api_key_manager:
            if error_type == "authentication":
                # Block only this credential in the live session; do not paint it as quota-exhausted.
                self.api_key_manager.mark_key_exhausted(worker_key)
                mark_auth = getattr(self.settings_manager, "mark_key_auth_status", None)
                if callable(mark_auth):
                    try:
                        mark_auth(
                            worker_key,
                            "rejected",
                            reason=str(original_exception or "provider authentication rejected"),
                            http_status=getattr(original_exception, "http_status", None),
                        )
                    except Exception:
                        pass
                self._post_event('log_message', {
                    'message': f"[MANAGER-AUTH] ⛔ Ключ …{worker_key[-4:]} отклонён Gemini и исключён из текущей ротации; квота не помечается исчерпанной.{reason_text}"
                })
            elif error_type == "quota_exceeded":
                self.api_key_manager.mark_key_exhausted(worker_key)
                self._post_event('log_message', {'message': f"[MANAGER] Ключ …{worker_key[-4:]} помечен как исчерпанный.{reason_text}"})
            elif error_type == "temporary_pause":
                # Мы здесь только потому, что on_event уже проверил наличие замены.
                # Просто выполняем приказ: ставим ключ на паузу.
                delay_seconds = getattr(original_exception, 'delay_seconds', 60)
                self.api_key_manager.pause_key(worker_key)
                self._post_event('log_message', {'message': f"[MANAGER] ⏸️ Ключ …{worker_key[-4:]} на принудительной паузе на {delay_seconds} сек.{reason_text}"})
                QtCore.QTimer.singleShot(
                    max(0, int(delay_seconds * 1000)),
                    lambda key=worker_key, session=worker_session: self._resume_and_relaunch(key, session)
                )
        self.shutting_down_workers.add(worker_id)
        if worker_key:
            self._post_event('log_message', {'message': f"[MANAGER] Отправка приказа на грациозное завершение воркеру …{worker_id[-4:]} (ключ: …{worker_key[-4:]})."})
        event = {
            'event': 'graceful_shutdown_requested',
            'source': 'TranslationEngine',
            'session_id': worker_session,
            'data': {'target_worker_id': worker_id}
        }
        self.bus.event_posted.emit(event)
        if self._try_launch_replacement():
            self._post_event('worker_rotated', {'old_worker_id': worker_id})
        self._check_if_session_finished()


    def _resume_and_relaunch(self, key_to_resume, worker_session):
        # Возвращает из паузы только ключ той сессии, которая поставила таймер.
        if worker_session != self.session_id or self.is_cancelled or not self.session_id:
            return
        if not self.api_key_manager or key_to_resume not in self.api_key_manager.api_keys:
            return
        self._post_event('log_message', {'message': f"[MANAGER] ⏰ Пауза для ключа …{key_to_resume[-4:]} истекла. Ключ возвращен в работу."})
        if self.api_key_manager:
            self.api_key_manager.resume_key(key_to_resume)
        # После "разбана" сразу же проверяем, не нужно ли запустить нового воркера
        # (например, если сессия еще идет, но ключей не хватало)
        self._try_launch_replacement()


    def apply_live_capacity_update(self, api_keys: list[str], num_instances: int, provider: str | None) -> bool:
        # Расширяет ключи и число воркеров текущей сессии без рестарта и без уменьшения уже выданной capacity.
        if not self.session_id or self.is_cancelled or self.is_session_finishing or not self.api_key_manager or not self.executor:
            return False
        session_provider = self.session_settings.get('provider')
        if provider != session_provider:
            self._post_event('log_message', {'message': f"[LIVE-SCALE] Изменение отклонено: активная сессия использует provider '{session_provider}'."})
            return False
        current_keys = list(dict.fromkeys(self.session_settings.get('api_keys') or []))
        requested_keys = list(dict.fromkeys(key for key in (api_keys or []) if key))
        current_key_set = set(current_keys)
        new_keys = [key for key in requested_keys if key not in current_key_set]
        added_keys = self.api_key_manager.add_keys(new_keys)
        if added_keys:
            current_keys.extend(added_keys)
            self.session_settings['api_keys'] = current_keys
            self.executor.grow(len(current_keys))
        current_limit = max(1, int(self.session_settings.get('num_instances', 1) or 1))
        try:
            requested_limit = max(1, int(num_instances))
        except (TypeError, ValueError):
            requested_limit = current_limit
        target_limit = min(max(current_limit, requested_limit), len(current_keys))
        capacity_changed = target_limit != current_limit
        self.session_settings['num_instances'] = target_limit
        if added_keys or capacity_changed:
            self._post_event('log_message', {
                'message': f"[LIVE-SCALE] Ключей: {len(current_keys)}, воркеров: {current_limit}→{target_limit}, добавлено ключей: {len(added_keys)}."
            })
        if added_keys and self._awaiting_key_replenishment:
            self._awaiting_key_replenishment = False
            self._post_event('log_message', {
                'message': f"[KEY-POOL] Подключено свободных ключей: {len(added_keys)}. Продолжаю незавершённую очередь."
            })
        executable_getter = getattr(self.task_manager, 'has_executable_work', None) if self.task_manager else None
        has_work = executable_getter() if callable(executable_getter) else bool(self.task_manager and self.task_manager.has_pending_tasks())
        if has_work and len(self.active_workers_map) < target_limit:
            if not self.ramp_up_timer.isActive():
                self.ramp_up_timer.start(self.RAMP_UP_INTERVAL_MS)
            self._launch_next_from_ramp_up()
        return True

