"""One-button linked-network workflow tests without relying on installed Qt.

Extract the production class methods through Python's AST and run them with
lightweight UI stand-ins. This verifies transitions while actual Chromium
interaction remains covered by the browser worker tests.
"""
from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace


UI = Path(__file__).resolve().parents[1] / 'src/full_cycle_app/linked_network/ui.py'


class _Timer:
    @staticmethod
    def singleShot(_delay, callback):
        callback()


class _MessageBox:
    @staticmethod
    def question(*a, **kw):
        raise AssertionError('One-click flow must not prompt for a second confirmation')

    @staticmethod
    def warning(*a, **kw):
        raise AssertionError('No warning expected in a successful one-click flow')


class _Signal:
    def __init__(self):
        self.connections = []

    def connect(self, callback):
        self.connections.append(callback)


class _SyncWorker:
    instances = []

    def __init__(self, **kwargs):
        self.options = kwargs
        self.progress = _Signal()
        self.source_checked = _Signal()
        self.manual_access_needed = _Signal()
        self.finished_work = _Signal()
        self.failed = _Signal()
        self.finished = _Signal()
        self.started = False
        self.instances.append(self)

    def start(self):
        self.started = True


class _Ledger:
    def __init__(self):
        self.statuses = []
        self.final = None
        self.skips = {}
        self.snapshot = {}

    def finish_group_scan(self, site, scope, ids, scan_id):
        return self.snapshot.copy()

    def scan_skips(self, site, scope, scan_id):
        return self.skips.copy()

    def group(self, site, scope, members):
        return {'scan_completed_at': 'anything', 'status': 'scanned'}

    def group_status(self, site, scope, members, status, *, scan_id=''):
        self.statuses.append(status)


def _ui_class():
    source = UI.read_text(encoding='utf-8')
    parsed = ast.parse(source)
    klass = next(node for node in parsed.body
                 if isinstance(node, ast.ClassDef) and node.name == 'ConnectedNetworkTab')
    # No Qt widgets are created: real production method bodies are compiled.
    functions = [node for node in klass.body if isinstance(node, ast.FunctionDef)]
    cls = ast.ClassDef(name='FlowUI', bases=[], keywords=[], body=functions,
                       decorator_list=[])
    code = compile(ast.fix_missing_locations(ast.Module(body=[
        ast.ImportFrom(module='__future__', names=[ast.alias(name='annotations')], level=0), cls
    ], type_ignores=[])), str(UI), 'exec')
    namespace = {'QTimer': _Timer, 'QMessageBox': _MessageBox,
                 'ConnectedSyncWorker': _SyncWorker}
    exec(code, namespace)
    return namespace['FlowUI']


def _setup():
    Flow = _ui_class()
    tab = Flow.__new__(Flow)
    tab._books = [{'book_id':i,'title':str(i)} for i in (1,2,3,4)]
    tab._selected_ids = lambda: {1,2,3,4}
    tab._selected_books = lambda: list(tab._books)
    tab._scope = lambda: ('rulate',17)
    tab._account = lambda: {'id':17, 'login':'test'}
    tab._busy = lambda: False
    tab._is_planning = lambda: False
    tab._is_finalizing = lambda: False
    tab._selection_timer = SimpleNamespace(stop=lambda:None)
    tab._plan_token = 0
    tab._auto_apply_token = None
    tab._one_click_selected = False
    tab._one_click_scope = None
    tab._one_click_members = set()
    tab._plan_worker = None
    tab._plan_pending = None
    tab._plan = None
    tab._plan_mode = None
    tab._scan_pending_plan = False
    tab._scan_books = []
    tab._scan_id = 'scan-test'
    tab._scan_skips = {}
    tab._group_key = 'group-test'
    tab._group_status = 'scanned'
    tab._group_fresh = True
    tab._plan_verified = True
    tab._snapshot_complete = True
    tab._scan_members = set(tab._selected_ids())
    tab._plan_books = list(tab._books)
    tab._observed = {1:{2},2:{3},3:{4},4:{1}}
    tab._verified_sources = 0
    tab._active_worker_phase = ''
    tab._approved = False
    tab._worker = None
    tab.ledger = _Ledger()
    tab.ledger.snapshot = tab._observed
    tab.ledger.skips = {}
    tab.pause = SimpleNamespace(value=lambda:0.5)
    tab._log_lines = []
    tab._log = tab._log_lines.append
    tab._update_actions = lambda:None
    tab._refresh_stats = lambda:None
    tab._refresh_group_selector = lambda:None
    tab._show_table = lambda:None
    tab._fresh_scan = lambda meta:True
    return tab


def test_primary_button_dispatches_selected_vs_full_catalog():
    tab = _setup()
    actions = []
    tab.start_selected = lambda:actions.append('selected')
    tab.start_direct = lambda:actions.append('all')
    tab.start_chosen_or_all()
    tab._selected_ids = lambda:set()
    tab.start_chosen_or_all()
    tab._selected_ids = lambda:{1}
    tab.start_chosen_or_all()
    assert actions == ['selected','all']


def test_single_click_scan_to_plan_and_auto_apply_without_confirm():
    tab = _setup()
    events = []
    tab._begin_scan = lambda books,mode:events.append(('scan',mode,len(books)))
    tab.start_chosen_or_all()
    assert events == [('scan','selected',4)]
    assert tab._one_click_selected
    assert tab._one_click_members == {1,2,3,4}
    # The read-only scan completes while Chrome's QThread is still running.
    tab._busy = lambda:True
    tab._scan_mode = 'selected'
    tab._scan_finished({'scan_id':'scan-test','count':4})
    assert tab._scan_pending_plan is True
    assert not any(name == 'apply' for name,*_ in events)
    # The browser thread actually ends before starting the CPU-heavy planner.
    tab._busy = lambda:False
    def enqueue(books, *, mode, auto_apply=False):
        events.append(('plan',mode,auto_apply))
        tab._auto_apply_token = tab._plan_token
        return True
    tab._request_plan = enqueue
    tab._thread_finished()
    assert ('plan','selected',True) in events
    # Plan is ready, no user approval is required to start Pass 2.
    tab._plan = SimpleNamespace(unreachable=0, warnings=(), add=((2,4),),
                                links={1:{2},2:{3,4},3:{4},4:{1}})
    tab._plan_mode = 'selected'
    tab._remaining_ops = lambda:[('add',2,4)]
    tab._plan_worker = SimpleNamespace(deleteLater=lambda:None)
    tab.sender = lambda:tab._plan_worker
    tab.apply_selected = lambda *,auto=False:events.append(('apply',auto))
    tab._plan_thread_finished()
    assert events[-1] == ('apply',True)
    assert tab._auto_apply_token is None


def test_verified_second_pass_starts_chrome_without_confirmation():
    _SyncWorker.instances.clear()
    tab = _setup()
    tab._plan = SimpleNamespace(unreachable=0, warnings=(), add=((2,4),))
    tab._plan_mode = 'selected'
    tab._remaining_ops = lambda:[('add',2,4)]
    tab._sync_progress = lambda state:None
    tab._manual_access_needed = lambda message:None
    tab._sync_finished = lambda state:None
    tab._worker_failed = lambda message:None
    tab._thread_finished = lambda:None
    tab.apply_selected(auto=True)
    assert tab.ledger.statuses == ['applying']
    assert len(_SyncWorker.instances) == 1
    worker = _SyncWorker.instances[0]
    assert worker.started
    assert worker.options['operations'] == [('add',2,4)]
    assert worker.options['strict_snapshot'] is True
    assert worker.options['verify_all_sources'] is True
    assert worker.options['internal_only'] is True


def test_cancelled_planning_cannot_start_unrequested_writes():
    tab = _setup()
    tab._begin_scan = lambda books,mode:None
    tab.start_selected()
    tab._plan_worker = SimpleNamespace(deleteLater=lambda:None)
    tab.sender = lambda:tab._plan_worker
    tab._plan = SimpleNamespace(unreachable=0)
    tab._plan_mode = 'selected'
    tab._auto_apply_token = tab._plan_token
    tab._remaining_ops = lambda:[('add',2,4)]
    calls=[]
    tab.apply_selected = lambda *,auto=False:calls.append(auto)
    tab._is_planning = lambda:True
    tab.stop_worker()
    tab._plan_thread_finished()
    assert calls == []
    assert tab._one_click_selected is False


def test_unreachable_plan_or_insufficient_access_does_not_write():
    tab = _setup()
    tab._begin_scan = lambda books,mode:None
    tab.start_selected()
    tab._plan = SimpleNamespace(unreachable=2,warnings=('Нет свободных мест',))
    tab._plan_mode = 'selected'
    tab._remaining_ops = lambda:[]
    calls=[]
    tab.apply_selected = lambda *,auto=False:calls.append(auto)
    tab._continue_one_click_selected()
    assert calls == []
    assert tab._one_click_selected is False
    assert any('Запись' in item or 'Сеть' in item for item in tab._log_lines)
