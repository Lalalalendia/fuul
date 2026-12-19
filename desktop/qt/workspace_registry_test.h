#pragma once
class Window;
int runWorkspaceRegistryTest(Window &window);
int runWorkspaceRegistryReopen(Window &window);
int runWorkspaceMonitorFlagTest(Window &window, bool reopen);
int runWorkspaceErolateTest(Window &window);

class QString;
int runWorkspaceSourceTest(Window &window, const QString &root, bool reopen);

int runWorkspaceGlossaryTest(Window &window, const QString &root, bool reopen, bool generation=false, bool publication=false);

int runWorkspaceAutomationRecoveryTest(Window &window);
