from __future__ import annotations


class BoostyMainWindowActions:
    def _open_boosty_planner(self) -> None:
        from full_cycle_app.boosty.manager_ui import BoostyBookManagerWindow

        selected_project_id = 0
        try:
            selected_project_id = int(self._selected_project_id() or 0)
        except Exception:
            selected_project_id = 0
        # Source-account selection controls the initial book filter only;
        # it never changes the common Boosty publishing identity.
        try:
            rulate_account_id = int(self.accounts_widget.selected_account_id() or 0)
        except Exception:
            rulate_account_id = 0
        window = getattr(self, "_boosty_window", None)
        if window is None:
            window = BoostyBookManagerWindow(
                project_store=self._project_store,
                selected_project_id=selected_project_id,
                preferred_rulate_account_id=rulate_account_id,
                parent=self,
            )
            self._boosty_window = window
            window.finished.connect(lambda _result: setattr(self, "_boosty_window", None))
        window.show()
        window.raise_()
        window.activateWindow()

    def _shutdown_boosty(self) -> None:
        window = getattr(self, "_boosty_window", None)
        if window is not None:
            try:
                if hasattr(window, "shutdown"):
                    window.shutdown()
                elif hasattr(window, "controller"):
                    window.controller.shutdown()
            except Exception:
                pass
