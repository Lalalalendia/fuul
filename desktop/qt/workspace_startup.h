#pragma once
#include <QString>

// Empty testRoot is the ordinary user entrypoint. The explicit test root
// exercises the same import and open path without a native file-picker.
int runWorkspace(const QString &testRoot = {}, const QString &explicitProfile = {});
int runPortableHealthCheck(const QString &database);
