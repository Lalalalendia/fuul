"""Regression tests for UI starvation in the two-pass network planner."""
from __future__ import annotations

import ast
from pathlib import Path
import random
import time

import pytest

from full_cycle_app.linked_network.planning import PlanRequest, compute_plan
from full_cycle_app.linked_network.repository import NetworkStore
from full_cycle_app.linked_network.selected_planner import plan_selected


UI = (Path(__file__).resolve().parents[1] /
      'src/full_cycle_app/linked_network/ui.py')


def _method(name):
    source = UI.read_text(encoding='utf-8')
    return next(ast.get_source_segment(source, method)
                for method in ast.walk(ast.parse(source))
                if isinstance(method, ast.FunctionDef) and method.name == name)


def test_selection_change_does_not_rebuild_309_rows_or_plan_graph():
    selection = _method('_selection_changed')
    assert 'self._selection_timer.start()' not in selection
    assert 'self._show_table()' not in selection
    assert 'self._restore_selected_snapshot()' not in selection
    assert 'self._calculate_plan(' not in selection
    assert 'self._plan_token += 1' in selection


def test_cpu_heavy_tasks_are_in_qthreads_and_results_are_checked_for_staleness():
    text = UI.read_text(encoding='utf-8')
    assert 'class _NetworkPlanWorker(QThread):' in text
    assert 'self.ready.emit(compute_plan(self.store, self.request))' in text
    assert 'class _NetworkFinalizeWorker(QThread):' in text
    assert 'essential_managed_edges(self.observed, managed)' in text
    assert 'self._plan_request_current(request)' in _method('_plan_ready')
    assert 'self._plan_request_current(request)' in _method('_plan_failed')
    assert 'self._scan_pending_plan = True' in _method('_scan_finished')
    assert "self._request_plan(books, mode='selected'," in _method('_thread_finished')
    assert 'auto_apply=self._one_click_selected' in _method('_thread_finished')
    assert 'self._plan_worker' in _method('can_close') or 'self._is_planning()' in _method('can_close')
    assert 'self.table.setUpdatesEnabled(True)' in _method('_show_table')
    assert 'finally:' in _method('_show_table')


def test_selected_group_plan_loads_complete_scan_without_ui_or_site_changes(tmp_path):
    db = NetworkStore(tmp_path/'linked-network.sqlite3')
    try:
        ids=(2,3,4)
        key=db.begin_group_scan('rulate',17,ids,'scan1')
        edges={2:{3},3:{4},4:{2}}
        for bid in ids:
            db.mark_group_scan_row('rulate',17,key,bid,edges[bid],'scan1')
        db.finish_group_scan('rulate',17,ids,'scan1')
        req=PlanRequest(
            token=1,site='rulate',scope_id=17,
            books=tuple({'book_id':bid,'title':str(bid)} for bid in ids),
            mode='selected',scan_id='scan1',scan_members=frozenset(ids),
            snapshot_complete=True,observed={})
        result=compute_plan(db,req)
        assert result.verified
        assert result.plan.add==()
        assert result.plan.diameter==2
        assert result.metadata['group_key']==key
        assert result.observed==edges
        assert db.group('rulate',17,ids)['status']=='scanned'
        assert db.managed('rulate',17)=={}
    finally:
        db.close()


def test_stale_selected_scan_cannot_override_new_snapshot(tmp_path):
    db=NetworkStore(tmp_path/'linked-network.sqlite3')
    try:
        ids=(2,3)
        key=db.begin_group_scan('rulate',17,ids,'newscan')
        for bid in ids:
            db.mark_group_scan_row('rulate',17,key,bid,[],'newscan')
        db.finish_group_scan('rulate',17,ids,'newscan')
        req=PlanRequest(token=1,site='rulate',scope_id=17,
            books=tuple({'book_id':bid,'title':str(bid)} for bid in ids),
            mode='selected',scan_id='oldscan',scan_members=frozenset(ids),
            snapshot_complete=True,observed={})
        with pytest.raises(ValueError,match='другой проверке'):
            compute_plan(db,req)
    finally:
        db.close()


def test_existing_mixed_links_are_not_deleted_and_planner_is_bounded():
    rng=random.Random(42)
    n=90
    ids=list(range(1,n+1))
    old={bid:({rng.choice(ids) for _ in range(2)}-{bid}) for bid in ids}
    books=[{'book_id':bid,'title':str(bid)} for bid in ids]
    t=time.monotonic()
    plan=plan_selected(books,old)
    assert time.monotonic()-t<10
    assert plan.remove==()
    assert all(old[s].issubset(plan.links[s]) for s in ids)
    assert not plan.unreachable


def test_large_group_finalization_is_conservative_and_bounded():
    from full_cycle_app.linked_network.selected_planner import essential_managed_edges
    ids = list(range(1, 95))
    # A bidirectional ring is connected, but the exact edge-by-edge
    # minimal-dependency search is too expensive for thousands of edges.
    observed = {
        node: {ids[(i + 1) % len(ids)], ids[(i - 1) % len(ids)]}
        for i, node in enumerate(ids)
    }
    candidates = {(node, target) for node in observed for target in observed[node]}
    t = time.monotonic()
    required = essential_managed_edges(observed, observed)
    assert time.monotonic()-t < 10
    assert required <= candidates
    assert len(required) >= len(candidates)-100
    # Nothing removed here changes the real website: the pruning algorithm
    # only decides which confirmed edges must remain protected from later
    # whole-catalog optimizations.
